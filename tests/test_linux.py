#!/usr/bin/env python3
"""Linux tests (public): does the meter work on Linux (Xubuntu)? Need nothing outside this repository except
Python 3 (3.8 or later) and the duckdb program; standard library only; run the same on macOS and on Linux.
Nothing in ~/.claude or ~/.hermes is opened: every run gets its own made-up home, database and settings file in
test_tmp/linux/<part> (removed at the end when the part passed, kept when a check failed).

  python3 tests/test_linux.py            every part (A to E)
  python3 tests/test_linux.py B          the parts named (later tasks add parts)
  CLAUDE_METER_TEST_PYTHONS=/usr/bin/python3.12:/opt/py314/bin/python3 python3 tests/test_linux.py
                                         also run under these Pythons in A3, B7 and C5
  CLAUDE_METER_TEST_PROGRAM=/path/to/a/copy.py python3 tests/test_linux.py C
                                         part C tests that file instead of linux/claude-meter-linux.py (to show
                                         that its checks fail on a broken copy)

Part A, the counter usage_check.py:
  A1 no macOS-only module, word or command in the code; every program it starts is duckdb, but for one call in
     ask_claude_code() that starts claude (the subscription limits)
  A2 a home whose only duckdb is ~/.duckdb/cli/latest/duckdb (where the duckdb.org install script puts it), with
     an empty PATH: found; without it: the "duckdb program not found" text and exit code 1
  A3 the fixture figures equal the sums worked out here from the fixture's tokens and prices.csv, the same under
     every Python found
  A4 the duckdb program has time zone support without the network (localtimestamp, extension icu)
  A5 with TZ set to two zones, the week (Friday 06:00) and the time follow that zone
  A6 with LANG=C / LC_ALL=C (as a service may have) and with no locale at all, non-ASCII folder and model names
     give the same figures as with LANG=en_US.UTF-8

Part B, the terminal front end linux/claude-meter-linux.py (run from a copy of the code in test_tmp/linux/B/code):
  B1 standard modules only, no macOS-only word; the only programs it starts are the counter [sys.executable,
     SCRIPT, ...] and its own count-once [sys.executable, PROGRAM, "count-once", ...]; of the plugin it uses text,
     settings and constants only, never its main loop
  B2 loading the plugin leaves no plugin/__pycache__; status writes nothing outside its case folder
  B3 status --json is the counter's line; status --short and the long text match the sums by hand; no SwiftBar
     syntax and no "Mac" in the text; options and CLAUDE_METER_* variables (an option wins)
  B4 sources off, not found, switched with set-source (other settings kept; wrong usage: exit 2)
  B5 no duckdb anywhere: exit 1, the warning sign, the counter's own text
  B6 watch: a line per new figure; SIGTERM, SIGINT, SIGHUP, the parent gone: exit 0, nothing left; a killed counter
     is said and restarted; on a terminal one line is rewritten in place
  B7 status --short under every Python found

Part C, the background counter and the panel item (serve, genmon, count-once, print-unit; code copy in
test_tmp/linux/C/code; every Python start noted by a sitecustomize.py hook in test_tmp/linux/C/hook):
  C1 the two allowed kinds of started program; no network and no macOS-only module
  C2 serve: the status file (keys, figure = usage_check.py --status, a new response), never half written; a
     second serve exits 1; SIGTERM: exit 0, file removed; its parent gone: keeps running; SIGKILL: its counter exits
  C3 genmon: '$-.--' then the figure; the 30 second rule; 8 calls at once: one count; escaping of & < >; the click
     line only with xfce4-terminal on PATH; broken files, a folder that cannot be written, no plugin: exit 0
  C4 print-unit: ExecStart words, quoting, refused paths; run with a systemd user service's environment
  C5 serve and genmon under every Python found

Part E, README.md against the programs (CLAUDE_METER_TEST_README=/path/to/a/copy.md checks that file instead):
  E1 the headings '## N.' run from 1 to 14; every 'section N' names an existing section
  E2 every command after 'claude-meter-linux.py' is one of the program's (from its own parser), every user command
     is in section 12, every --option written after a command is an option of that command
  E3 the code blocks of section 12 are the lines linux/install_linux.sh prints in an 'everything present' run
     (with the example folder /home/you/claude-meter and Python /usr/bin/python3); the panel steps; the nohup line
  E4 the apt and curl lines are those of linux/install_linux.sh, character for character
  E5 the places searched for duckdb in section 4 are DUCKDB_PLACES of usage_check.py, in the same order
  E6 the environment variables of section 12 are read by the programs; its exit codes are the docstring's
  E7 the README says that the Linux part has not been run on real Linux
"""
import ast
import csv
import io
import json
import os
import re
import select
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import tokenize
from datetime import datetime, timedelta, timezone

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # from the file's own place: works in a copy
FIX = os.path.join(REPO, "tests", "fixture")
SCRIPT = os.path.join(REPO, "usage_check.py")
TMP = os.path.join(REPO, "test_tmp", "linux")      # each part works only in TMP/<letter>
PY = sys.executable
sys.dont_write_bytecode = True                     # no __pycache__ next to build_fixture.py
sys.path.insert(0, FIX)
import build_fixture  # noqa: E402

FAILS, SKIPS = [], []
SKIP_KEYS = ("time", "hours_left")                 # change from one run to the next
KINDS_CC = ["usd_input", "usd_write_5m", "usd_write_1h", "usd_cache_read", "usd_output"]
KINDS_HE = ["usd_input", "usd_write_1h", "usd_cache_read", "usd_output"]   # Hermes cache writes: 1 hour price
# made by the meter that runs from this folder at the same time; never by these tests
LIVE_FILES = ("usage.duckdb", "usage.duckdb.wal", "status.json")


def ok(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)))
    if not cond:
        FAILS.append(name)
    return cond


def skip(name, reason):
    print("SKIP " + name + "  " + reason)
    SKIPS.append(name)


def info(text):
    print("     " + text)


def near(a, b, eps=1e-9):
    return a is not None and b is not None and abs(a - b) < eps


def stable(d):
    return {k: v for k, v in d.items() if k not in SKIP_KEYS}


# ---------------------------------------------------------------- what usage_check.py says about itself

def script_text(path=SCRIPT):
    with open(path, encoding="utf-8") as f:
        return f.read()


def script_constant(name, path=SCRIPT):
    """-> (value, ast node) of a top level NAME = literal in usage_check.py, or (None, None)."""
    try:
        tree = ast.parse(script_text(path))
    except (OSError, SyntaxError):
        return None, None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            try:
                return ast.literal_eval(node.value), node
            except ValueError:
                return None, node
    return None, None


def duckdb_places():
    places, _ = script_constant("DUCKDB_PLACES")
    return places if isinstance(places, list) else []


def find_duckdb(env=None):
    """The same search order as usage_check.py (without settings.json): CLAUDE_METER_DUCKDB, DUCKDB_PLACES as
    written in usage_check.py, then PATH."""
    env = os.environ if env is None else env
    home = env.get("HOME") or os.path.expanduser("~")
    for p in [env.get("CLAUDE_METER_DUCKDB")] + [home + x[1:] if x.startswith("~/") else x for x in duckdb_places()]:
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return shutil.which("duckdb", path=env.get("PATH"))


DUCKDB = find_duckdb()
CLEAN = ("AI_AGENT", "CLAUDE_METER_SETTINGS", "CLAUDE_METER_DUCKDB", "CLAUDE_METER_FAKE_NOW", "CLAUDE_METER_DB",
         "CLAUDE_METER_PRICES", "CLAUDE_METER_MODEL_NAMES", "CLAUDE_METER_WATCH_STATS",
         # set by some shells and agents; they would hide what the locale does (A6) or break another Python (A3)
         "PYTHONUTF8", "PYTHONIOENCODING", "PYTHONCOERCECLOCALE", "PYTHONHOME", "PYTHONPATH")
ENV = {k: v for k, v in os.environ.items() if k not in CLEAN}


def env_for(home, **extra):
    """The environment of a run: made-up home, temporary files under TMP, no meter variables. extra: None removes."""
    e = dict(ENV, HOME=home, TMPDIR=os.path.join(TMP, "tmpdir"))
    for k, v in extra.items():
        if v is None:
            e.pop(k, None)
        else:
            e[k] = v
    return e


# ---------------------------------------------------------------- a made-up home

class Case:
    """One made-up home (HOME/.claude/projects, HOME/.hermes/state.db), copies of the fixture prices.csv and
    model_names.csv, one settings file; one database per run name."""
    def __init__(self, part, name, claude=True, hermes=True, duckdb_path=None):
        self.root = os.path.join(TMP, part, name)
        os.makedirs(self.root)
        self.home = os.path.join(self.root, "home")
        os.makedirs(self.home)
        self.ws = build_fixture.week_start()
        if claude:
            build_fixture.build_claude(self.home, self.ws)
        if hermes:
            build_fixture.build_hermes(self.home, self.ws)
        self.projects = os.path.join(self.home, ".claude", "projects")
        self.state_db = os.path.join(self.home, ".hermes", "state.db")
        self.prices = os.path.join(self.root, "prices.csv")
        self.names = os.path.join(self.root, "model_names.csv")
        shutil.copyfile(os.path.join(FIX, "prices.csv"), self.prices)
        shutil.copyfile(os.path.join(FIX, "model_names.csv"), self.names)
        self.settings = os.path.join(self.root, "settings.json")
        s = {"look": "text", "interval": 0.5, "sources": {"claude_code": True, "hermes": True},
             "claude_code_folder": self.projects, "hermes_db": self.state_db,
             "duckdb_path": DUCKDB if duckdb_path is None else duckdb_path}
        with open(self.settings, "w", encoding="utf-8") as f:
            json.dump(s, f)

    def db(self, run="usage"):
        return os.path.join(self.root, run + ".duckdb")

    def run(self, *a, py=PY, env=None, db="usage"):
        """usage_check.py with every path given (never the real database, settings or sources)."""
        cmd = [py, "-B", SCRIPT, "--db", self.db(db), "--settings", self.settings, "--root", self.projects,
               "--hermes-db", self.state_db, "--prices", self.prices, "--model-names", self.names] + list(a)
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self.root, timeout=120,
                           env=env if env is not None else env_for(self.home))
        return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")

    def status(self, **kw):
        """-> (exit code, the JSON line as a dict or None, stderr)."""
        code, out, err = self.run("--status", **kw)
        try:
            return code, json.loads(out), err
        except ValueError:
            return code, None, err + " | stdout: " + out


def hand_figures(c):
    """This week's figures worked out here, without the meter: every response of the transcripts once (by message
    id, the line with the most output tokens), side from the folder subagents, this week's local times only;
    Hermes counters from state.db (mapped by model_names.csv, cache writes at the 1 hour price); dollars = tokens
    times prices.csv / 1e6; counted = no and a missing price as the meter defines them."""
    with open(c.prices, encoding="utf-8", newline="") as f:
        prices = {r["price_key"]: r for r in csv.DictReader(f)}
    with open(c.names, encoding="utf-8", newline="") as f:
        names = {r["hermes_model"]: r["price_key"] for r in csv.DictReader(f)}
    end = c.ws + timedelta(days=7)

    def usd(key, tokens, kinds):
        if key not in prices:
            return None
        return sum(t * float(prices[key][k]) for t, k in zip(tokens, kinds)) / 1e6

    rows = {}

    def add(key, n, dollars):
        r = rows.setdefault(key, [0, 0.0])
        r[0] += n
        r[1] = None if r[1] is None or dollars is None else r[1] + dollars

    best = {}
    for d, _, files in os.walk(c.projects):
        for n in files:
            if not n.endswith(".jsonl"):
                continue
            p = os.path.join(d, n)
            side = "subagent" if "subagents" in os.path.relpath(p, c.projects).split(os.sep) else "main"
            with open(p, encoding="utf-8") as f:
                for line in f:
                    j = json.loads(line)
                    m = j.get("message")
                    if j.get("type") != "assistant" or not isinstance(m, dict) or not m.get("usage") or not m.get("id"):
                        continue
                    u = m["usage"]
                    cc = u.get("cache_creation") or {}
                    w5 = cc.get("ephemeral_5m_input_tokens", 0) if cc else u.get("cache_creation_input_tokens", 0)
                    tokens = [u.get("input_tokens", 0), w5, cc.get("ephemeral_1h_input_tokens", 0),
                              u.get("cache_read_input_tokens", 0), u.get("output_tokens", 0)]
                    t = datetime.strptime(j["timestamp"].replace("Z", "+0000"), "%Y-%m-%dT%H:%M:%S.%f%z")
                    t = t.astimezone().replace(tzinfo=None)
                    if m["id"] not in best or tokens[4] > best[m["id"]][3][4]:
                        best[m["id"]] = (t, side, m.get("model"), tokens)
    for t, side, model, tokens in best.values():
        if c.ws <= t < end:
            add(("claude_code", side, model), 1, usd(model, tokens, KINDS_CC))
    if os.path.isfile(c.state_db):
        con = sqlite3.connect("file:" + c.state_db + "?mode=ro", uri=True)
        hrows = con.execute("SELECT s.source, u.model, u.api_call_count, u.input_tokens, u.cache_write_tokens, "
                            "u.cache_read_tokens, u.output_tokens, u.last_seen FROM session_model_usage u "
                            "LEFT JOIN sessions s ON s.id = u.session_id").fetchall()
        con.close()
        for source, model, n, i, cw, cr, o, last in hrows:
            if c.ws <= datetime.fromtimestamp(last) < end:
                key = names.get(model, model)
                add(("hermes", "subagent" if source == "subagent" else "main", key), n, usd(key, [i, cw, cr, o], KINDS_HE))

    def counted(model):
        return model not in prices or (prices[model].get("counted") or "").strip().lower() != "no"

    by_model = {k: v for k, v in rows.items() if counted(k[2])}
    total = lambda src: sum(v[1] for k, v in by_model.items() if v[1] is not None and k[0] in src)
    return dict(usd=total(("claude_code", "hermes")), usd_claude_code=total(("claude_code",)),
                usd_hermes=total(("hermes",)), by_model=by_model,
                unpriced=sorted({k[2] for k, v in by_model.items() if v[1] is None}),
                not_counted=sorted(k[2] for k in rows if not counted(k[2])))


def figures_differ(d, h):
    """-> list of differences between a --status line and hand_figures (empty when equal)."""
    out = []
    for k in ("usd", "usd_claude_code", "usd_hermes"):
        if not near(d.get(k), h[k]):
            out.append("%s: meter %r, by hand %r" % (k, d.get(k), h[k]))
    got = {(m["source"], m["side"], m["model"]): [m["responses"], m["usd"]] for m in d.get("by_model") or []}
    if set(got) != set(h["by_model"]):
        out.append("by_model rows: meter %s, by hand %s" % (sorted(got), sorted(h["by_model"])))
    for k in set(got) & set(h["by_model"]):
        (gn, gu), (hn, hu) = got[k], h["by_model"][k]
        if gn != hn or (gu is None) != (hu is None) or (hu is not None and not near(gu, hu)):
            out.append("%s: meter %s responses $%r, by hand %s responses $%r" % (k, gn, gu, hn, hu))
    if sorted(d.get("unpriced") or []) != h["unpriced"]:
        out.append("unpriced: meter %r, by hand %r" % (d.get("unpriced"), h["unpriced"]))
    if sorted(m["model"] for m in d.get("not_counted") or []) != h["not_counted"]:
        out.append("not_counted: meter %r, by hand %r" % (d.get("not_counted"), h["not_counted"]))
    return out


def tree_paths(top, skip_dirs=(), skip_top=()):
    """Every path under top (relative), without the folders skip_dirs (relative to top) and the files skip_top."""
    out = set()
    for d, dirs, files in os.walk(top):
        rel = os.path.relpath(d, top)
        dirs[:] = [x for x in dirs if os.path.normpath(os.path.join(rel, x)) not in skip_dirs]
        for n in dirs + files:
            p = os.path.normpath(os.path.join(rel, n))
            if not (rel == "." and (n in skip_top or (n.startswith("tmp") and n.endswith(".csv")))):
                out.add(p)
    return out


def outside_snapshot():
    """What a test could create by mistake outside test_tmp/linux: paths in the project (its test_tmp/linux and .git
    left out; also usage.duckdb, its .wal and tmp*.csv at the top, which the meter running from this folder
    writes) and the names at the top of the real home folder (only listed, nothing opened)."""
    real_home = os.path.expanduser("~")
    return (tree_paths(REPO, skip_dirs=(os.path.join("test_tmp", "linux"), ".git"), skip_top=LIVE_FILES),
            set(os.listdir(real_home)) if os.path.isdir(real_home) else set())


def check_outside(name, before):
    after = outside_snapshot()
    new = sorted(after[0] - before[0]) + sorted("~/" + x for x in after[1] - before[1])
    ok(name, not new, "created: %s" % new)


# ---------------------------------------------------------------- part A: the counter usage_check.py

ALLOWED_MODULES = {  # standard library modules that exist on Linux and macOS in Python 3.8 to 3.14
    "argparse", "ast", "atexit", "base64", "binascii", "calendar", "codecs", "collections", "contextlib", "copy",
    "csv", "dataclasses", "datetime", "decimal", "enum", "errno", "fcntl", "fnmatch", "functools", "glob",
    "hashlib", "heapq", "io", "itertools", "json", "locale", "math", "operator", "os", "pathlib", "platform",
    "queue", "random", "re", "select", "shlex", "shutil", "signal", "sqlite3", "stat", "statistics", "string",
    "struct", "subprocess", "sys", "tempfile", "textwrap", "threading", "time", "traceback", "types", "typing",
    "urllib", "urllib.parse", "uuid", "zlib"}
MAC_WORDS = ["osascript", "sandbox-exec", "launchctl", "defaults write", "sw_vers", "xcode-select", "/Applications",
             "/Library/", "~/Library", "Library/", "/opt/homebrew"]
RUN_FUNCS = {"system", "popen", "startfile", "posix_spawn", "posix_spawnp", "fork", "forkpty"}   # of os


def code_tokens(text, tree):
    """-> [(line, text)] of the tokens of the file that are code: comments and docstrings left out."""
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                docs.add((first.value.lineno, first.value.col_offset))
    out = []
    for t in tokenize.generate_tokens(io.StringIO(text).readline):
        if t.type == tokenize.COMMENT or (t.type == tokenize.STRING and t.start in docs):
            continue
        out.append((t.start[0], t.string))
    return out


def starts_duckdb(expr, scope):
    """True when the command expr is a list whose first item is the name DUCKDB: [DUCKDB] + ..., or a name
    assigned (in the same function) only such lists."""
    if isinstance(expr, ast.List):
        return bool(expr.elts) and isinstance(expr.elts[0], ast.Name) and expr.elts[0].id == "DUCKDB"
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        return starts_duckdb(expr.left, scope)
    if isinstance(expr, ast.Name):
        vals = [n.value for n in ast.walk(scope) if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == expr.id for t in n.targets)]
        return bool(vals) and all(starts_duckdb(v, scope) for v in vals)
    return False


def a1_static():
    print("\nA1 static scan of usage_check.py")
    text = script_text()
    tree = ast.parse(text)
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            mods.add("." * node.level + (node.module or ""))
    info("modules imported: " + ", ".join(sorted(mods)))
    ok("A1 every imported module is a standard module that exists on Linux", mods <= ALLOWED_MODULES,
       "not allowed: %s" % sorted(mods - ALLOWED_MODULES))

    _, places = script_constant("DUCKDB_PLACES")
    pl = (places.lineno, getattr(places, "end_lineno", places.lineno)) if places else (0, -1)
    _, claude = script_constant("CLAUDE_PLACES")
    cl_lines = (claude.lineno, getattr(claude, "end_lineno", claude.lineno)) if claude else (0, -1)
    found = []
    for line, s in code_tokens(text, tree):
        for w in MAC_WORDS:
            if w in s and not (w == "/opt/homebrew" and (pl[0] <= line <= pl[1] or cl_lines[0] <= line <= cl_lines[1])):
                found.append((line, w))
    ok("A1 no macOS-only word in the code (comments and docstrings left out; /opt/homebrew only in DUCKDB_PLACES, "
       "lines %d-%d, and CLAUDE_PLACES)" % pl, not found, "found (line, word): %s" % sorted(set(found)))

    calls, bad, limits = [], [], []
    parents = {}
    for node in ast.walk(tree):
        for ch in ast.iter_child_nodes(node):
            parents[ch] = node
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            bad.append((node.lineno, "from subprocess import (calls not traceable)"))
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)):
            continue
        mod, fn = node.func.value.id, node.func.attr
        if mod == "os" and (fn in RUN_FUNCS or fn.startswith("exec") or fn.startswith("spawn")):
            bad.append((node.lineno, "os.%s starts a program" % fn))
        if mod != "subprocess":
            continue
        scope = node
        while scope in parents and not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
            scope = parents[scope]
        arg = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "args"), None)
        shell = any(k.arg == "shell" for k in node.keywords)
        good = arg is not None and starts_duckdb(arg, scope) and not shell
        if (getattr(scope, "name", "") == "ask_claude_code" and fn == "run" and not shell and isinstance(arg, ast.BinOp)
                and ast.dump(arg) == ast.dump(ast.parse("[prog] + CLAUDE_ARGS", mode="eval").body)):
            limits.append(node.lineno)
            info("line %d starts claude for the subscription limits" % node.lineno)
            continue
        calls.append("line %d subprocess.%s(%s) in %s: %s" % (
            node.lineno, fn, ast.dump(arg)[:40] if arg is not None else "?", getattr(scope, "name", "the module"),
            "first item of the command is DUCKDB" if good else "NOT traced to DUCKDB"))
        if not good:
            bad.append((node.lineno, "subprocess.%s not traced to [DUCKDB, ...]%s" % (fn, " (shell=)" if shell else "")))
    for cl in calls:
        info(cl)
    info("how: every call subprocess.<any>(cmd, ...) is found with ast; cmd must be a list starting with the name "
         "DUCKDB, list + ..., or a name assigned only such lists in the same function; os.system / popen / exec* / "
         "spawn* / fork and 'from subprocess import' are not allowed")
    ok("A1 every program started is duckdb (%d subprocess call(s), no other way of starting a program), but for one "
       "call of claude in ask_claude_code()" % len(calls), not bad and len(limits) == 1, (bad, limits))


def a2_found(before):
    print("\nA2 a home whose only duckdb is ~/.duckdb/cli/latest/duckdb, PATH an empty folder")
    places = duckdb_places()
    ok("A2 DUCKDB_PLACES lists ~/.duckdb/cli/latest/duckdb right after ~/.local/bin/duckdb",
       "~/.duckdb/cli/latest/duckdb" in places and "~/.local/bin/duckdb" in places
       and places.index("~/.duckdb/cli/latest/duckdb") == places.index("~/.local/bin/duckdb") + 1, places)
    empty = os.path.join(TMP, "A", "empty_path")
    os.makedirs(empty)
    real = os.path.realpath(DUCKDB)
    r = subprocess.run([real, "--version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV, timeout=60)
    words = r.stdout.decode("utf-8", "replace").split()
    version = words[0].lstrip("v") if words and words[0].startswith("v") else "0.0.0"

    c = Case("A", "a2_found", duckdb_path="")
    cli = os.path.join(c.home, ".duckdb", "cli")
    os.makedirs(os.path.join(cli, version))
    os.symlink(os.path.join(cli, version), os.path.join(cli, "latest"))   # as the install script: latest -> version
    marker = os.path.join(c.root, "duckdb_starts.txt")
    prog = os.path.join(cli, version, "duckdb")
    with open(prog, "w", encoding="utf-8") as f:   # stands in for the program: notes each start, then runs duckdb
        f.write("#!/bin/sh\necho started >> '%s'\nexec '%s' \"$@\"\n" % (marker, real))
    os.chmod(prog, 0o755)
    env = env_for(c.home, PATH=empty, CLAUDE_METER_DUCKDB=None)
    code, d, err = c.status(env=env)
    h = hand_figures(c)
    starts = open(marker).read().count("started") if os.path.exists(marker) else 0
    ok("A2 found: --status ok, exit 0, the week $%.6f equals the sum by hand $%.6f; the program at "
       "~/.duckdb/cli/latest/duckdb was started %d times" % (d["usd"] if d and d.get("usd") is not None else -1,
                                                             h["usd"], starts),
       code == 0 and d and d["ok"] is True and near(d["usd"], h["usd"]) and starts > 0, (code, d, err))
    info("made-up home after the run: " + ", ".join(sorted(tree_paths(c.home, skip_dirs=(".claude", ".hermes")))))

    help_text, _ = script_constant("DUCKDB_HELP")
    elsewhere = [p for p in places if not p.startswith("~/") and os.path.isfile(p) and os.access(p, os.X_OK)]
    if elsewhere:
        skip("A2 counter-check: without that file the search fails",
             "a duckdb program exists at %s (a place outside the home), so a made-up home cannot make the search "
             "fail on this computer" % elsewhere)
    else:
        c2 = Case("A", "a2_missing", duckdb_path="")
        code, d, err = c2.status(env=env_for(c2.home, PATH=empty, CLAUDE_METER_DUCKDB=None))
        ok("A2 counter-check: the same home without ~/.duckdb: exit 1, ok false, error = DUCKDB_HELP (%r)" % help_text,
           code == 1 and d and d["ok"] is False and help_text and d["error"] == help_text, (code, d, err))
    check_outside("A2 nothing was created outside test_tmp/linux (project folder, top of the real home)", before)


def other_pythons():
    """-> [(path, version)] of the Pythons >= 3.8 among /usr/bin/python3, this one, python3 on PATH and
    CLAUDE_METER_TEST_PYTHONS, one per real program."""
    cands = ["/usr/bin/python3", sys.executable, shutil.which("python3")] + \
        [p for p in os.environ.get("CLAUDE_METER_TEST_PYTHONS", "").split(":") if p]
    out, seen = [], set()
    for p in cands:
        if not p or not os.path.isfile(p) or not os.access(p, os.X_OK):
            continue
        try:
            r = subprocess.run([p, "-B", "-c", "import sys; print(sys.version.split()[0]); print(sys.executable); "
                                "print(int(sys.version_info >= (3, 8)))"], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, env=ENV, timeout=60)
            ver, exe, new_enough = r.stdout.decode().split("\n")[:3]
        except (OSError, ValueError, subprocess.TimeoutExpired):
            info("%s: could not be started, left out" % p)
            continue
        key = os.path.realpath(exe or p)
        if key in seen:
            continue
        seen.add(key)
        if new_enough != "1":
            info("%s: Python %s is older than 3.8, left out" % (p, ver))
            continue
        out.append((p, ver))
    return out


def a3_numbers():
    print("\nA3 the figures against the sums by hand, under every Python found")
    c = Case("A", "a3")
    h = hand_figures(c)
    info("by hand: the week $%.6f, Claude Code $%.6f, Hermes $%.6f; %d model rows; unpriced %s; not counted %s" % (
        h["usd"], h["usd_claude_code"], h["usd_hermes"], len(h["by_model"]), h["unpriced"], h["not_counted"]))
    code, d, err = c.status()
    ok("A3 --status ok under %s (Python %s)" % (PY, sys.version.split()[0]), code == 0 and d and d["ok"], (code, d, err))
    if not d:
        return
    diff = figures_differ(d, h)
    ok("A3 the week, Claude Code, Hermes and every model row (responses, dollars) equal the sums by hand",
       not diff, diff)
    pys = other_pythons()
    info("Pythons found: " + "; ".join("%s (%s)" % p for p in pys))
    if len(pys) < 2:
        ok("A3 only one Python found on this computer (%s): nothing to compare" % (pys[0][0] if pys else PY), True)
    for i, (p, ver) in enumerate(pys):
        code2, d2, err2 = c.status(py=p, db="py%d" % i)
        ok("A3 the same JSON line (apart from time and hours_left) under %s (Python %s)" % (p, ver),
           code2 == 0 and d2 is not None and stable(d2) == stable(d),
           (code2, err2, d2 and {k: (d.get(k), d2.get(k)) for k in set(d) | set(d2)
                                 if k not in SKIP_KEYS and d.get(k) != d2.get(k)}))


def a4_time_zones():
    print("\nA4 time zone support of the duckdb program, without the network")
    home = os.path.join(TMP, "A", "a4_home")
    os.makedirs(home)
    sql = ("SELECT 'I', extension_name, loaded, install_mode FROM duckdb_extensions() WHERE extension_name = 'icu';"
           "SELECT 'T', strftime(localtimestamp, '%Y-%m-%d %H:%M:%S');")
    t0 = datetime.now()
    r = subprocess.run([DUCKDB, "-list", "-noheader", "-separator", "|", "-c", sql], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, env=env_for(home), cwd=home, timeout=60)
    t1 = datetime.now()
    out = r.stdout.decode("utf-8", "replace")
    rows = {l.split("|")[0]: l.split("|")[1:] for l in out.splitlines() if "|" in l}
    if r.returncode or "T" not in rows:
        ok("A4 localtimestamp works", False, "the duckdb build has no built-in time zone support: %s %s"
           % (out, r.stderr.decode("utf-8", "replace")))
        return
    icu = rows.get("I")
    info("extension icu: %s" % ("not listed" if not icu else "loaded %s, install_mode %s" % (icu[1], icu[2])))
    t = datetime.strptime(rows["T"][0], "%Y-%m-%d %H:%M:%S")
    good = t0 - timedelta(seconds=5) <= t <= t1 + timedelta(seconds=5)
    if icu and icu[2] == "STATICALLY_LINKED":
        ok("A4 icu is built into the program (STATICALLY_LINKED); localtimestamp %s = Python's local time %s "
           "(within 5 s)" % (t, t0.strftime("%Y-%m-%d %H:%M:%S")), good, (t, t0, t1))
    else:
        ok("A4 localtimestamp %s = Python's local time %s (within 5 s); NOTE: icu is not statically linked (%s), "
           "the query still worked without the network" % (t, t0.strftime("%Y-%m-%d %H:%M:%S"), icu), good, (t, t0, t1))
    left = tree_paths(home)
    info("made-up home after the run: %s" % (", ".join(sorted(left)) or "empty"))


CHILD_NOW = ("import sys, time; sys.path.insert(0, %r); import build_fixture; from datetime import datetime, timedelta; "
             "ws = build_fixture.week_start(); print(ws.strftime('%%Y-%%m-%%d %%H:%%M:%%S')); "
             "print(datetime.now().strftime('%%Y-%%m-%%dT%%H:%%M:%%S')); "
             "print(((ws + timedelta(days=7)).timestamp() - time.time()) / 3600); print(time.strftime('%%z'))" % FIX)


def zone_minutes(z):
    return (1 if z[0] == "+" else -1) * (int(z[1:3]) * 60 + int(z[3:5]))


def a5_tz():
    print("\nA5 TZ in the environment: the week and the time follow that zone")
    c = Case("A", "a5", claude=False, hermes=False)
    got = {}
    for tz in ("America/New_York", "Asia/Tokyo"):
        env = env_for(c.home, TZ=tz)
        r = subprocess.run([PY, "-B", "-c", CHILD_NOW], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                           timeout=60)
        ws, now, left, zone = r.stdout.decode().split("\n")[:4]
        code, d, err = c.status(env=env, db=tz.replace("/", "_"))
        if not ok("A5 TZ=%s: --status ok" % tz, code == 0 and d and d["ok"], (code, d, err)):
            continue
        t, n = datetime.strptime(d["time"], "%Y-%m-%dT%H:%M:%S"), datetime.strptime(now, "%Y-%m-%dT%H:%M:%S")
        ok("A5 TZ=%s (UTC%s): week_start %s = the Friday 06:00 of that zone's local time (%s)" % (tz, zone,
           d["week_start"], ws), d["week_start"] == ws, d)
        ok("A5 TZ=%s: time %s = that zone's local time %s (within 5 s)" % (tz, d["time"], now),
           abs((t - n).total_seconds()) <= 5, (t, n))
        ok("A5 TZ=%s: hours_left %.4f (from duckdb's localtimestamp) = to that zone's Friday 06:00: %.4f "
           "(within 10 s)" % (tz, d["hours_left"], float(left)), abs(d["hours_left"] - float(left)) <= 10 / 3600.0,
           (d["hours_left"], left))
        got[tz] = (t, zone_minutes(zone))
    if len(got) == 2:
        (t1, z1), (t2, z2) = got["America/New_York"], got["Asia/Tokyo"]
        diff = (t2 - t1).total_seconds() / 60
        ok("A5 the two times differ by the zones' difference: %+.1f minutes, zones %+d minutes" % (diff, z2 - z1),
           z1 != z2 and abs(diff - (z2 - z1)) <= 1, (t1, t2, z1, z2))


def a6_locale():
    print("\nA6 locale: LANG=C / LC_ALL=C and no locale at all give the figures of LANG=en_US.UTF-8")
    c = Case("A", "a6")
    old = os.path.join(c.projects, "-made-up-project")
    new = os.path.join(c.projects, "-made-up-projé-日本")
    os.rename(old, new)
    t = build_fixture.at(c.ws, "+", 1, 5)[0]
    with open(os.path.join(new, "sitzung-ü.jsonl"), "w", encoding="utf-8") as f:   # a model without a price
        f.write(json.dumps({"type": "assistant", "timestamp": t, "sessionId": "made-up-ü", "message": {
            "id": "msg_fixture_ü1", "model": "test-model-ä", "role": "assistant", "usage": {
                "input_tokens": 100, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
                "output_tokens": 100}}}, ensure_ascii=False) + "\n")
    con = sqlite3.connect(c.state_db)
    con.execute("INSERT INTO sessions VALUES ('fixture-h3-ü', 'cli')")
    con.execute("INSERT INTO session_model_usage VALUES ('fixture-h3-ü', 'modèle-ü', 'made-up-provider', '', 'api', "
                "'', 1, 1000, 1000, 0, 0, ?, ?)", ((c.ws + timedelta(minutes=30)).timestamp(),
                                                   (c.ws + timedelta(minutes=31)).timestamp()))
    con.commit()
    con.close()
    h = hand_figures(c)
    base = {k: v for k, v in env_for(c.home).items() if not (k == "LANG" or k.startswith("LC_"))}
    runs = {}
    for name, extra in (("LANG=en_US.UTF-8", {"LANG": "en_US.UTF-8"}), ("LANG=C LC_ALL=C", {"LANG": "C", "LC_ALL": "C"}),
                        ("no LANG, no LC_*", {})):
        env = dict(base, **extra)
        r = subprocess.run([PY, "-B", "-c", "import locale, sys; print(locale.getpreferredencoding(False), "
                            "sys.flags.utf8_mode)"], stdout=subprocess.PIPE, env=env, timeout=60)
        code, d, err = c.status(env=env, db="locale%d" % len(runs))
        info("%s: Python's text encoding %s" % (name, r.stdout.decode().strip().replace(" ", ", UTF-8 mode ")))
        ok("A6 %s: --status ok" % name, code == 0 and d and d["ok"], (code, d, err))
        runs[name] = d
    first = runs["LANG=en_US.UTF-8"]
    if first:
        diff = figures_differ(first, h)
        ok("A6 LANG=en_US.UTF-8: figures equal the sums by hand, unpriced %s exactly" % h["unpriced"], not diff, diff)
    for name, d in runs.items():
        if name != "LANG=en_US.UTF-8" and first and d:
            ok("A6 %s: the same JSON line as LANG=en_US.UTF-8 (apart from time and hours_left)" % name,
               stable(d) == stable(first), {k: (first.get(k), d.get(k)) for k in first if first.get(k) != d.get(k)
                                            and k not in SKIP_KEYS})


def part_a():
    if not DUCKDB:
        ok("A the duckdb program was found (search order of usage_check.py)", False,
           "not found: install it from duckdb.org (see README.md)")
        return
    before = outside_snapshot()
    a1_static()
    a2_found(before)
    a3_numbers()
    a4_time_zones()
    a5_tz()
    a6_locale()
    check_outside("A nothing was created outside test_tmp/linux by part A", before)


# ---------------------------------------------------------------- part B: the terminal front end

PROG_REL = os.path.join("linux", "claude-meter-linux.py")
PLUGIN_REL = os.path.join("plugin", "claude-meter.py")
CODE = os.path.join(TMP, "B", "code")               # the copy of the code every part B run uses
PROG = os.path.join(CODE, PROG_REL)
B_ALLOWED = (ALLOWED_MODULES | {"importlib", "importlib.util"}) - {"urllib", "urllib.parse"}
WARN_SIGN = "\u26a0 "
SWIFTBAR = (" | ", "bash=", "color=", "font=", "param1=", "terminal=false", "image=", "---")
# what the program may use of the loaded plugin: text functions, settings functions, constants, TextMeter;
# never main(), start(), stop() or show() (they run the Mac's loop and write SwiftBar text)
PLUGIN_USE = {"SETTINGS", "SCRIPT", "opts", "check_opts", "read_settings", "sources_on", "set_source", "look",
              "interval", "settings_problem", "sources", "TextMeter", "text_menu", "usd", "clean", "POLL",
              "RESTART_SECONDS", "SOURCE_NAMES"}


def env_b(c, **extra):
    """A clean environment for a part B run: no AI_AGENT, no PYTHON* and no CLAUDE_METER_* of the caller, the
    case's home, temporary files inside the case folder. extra: None removes."""
    e = {k: v for k, v in os.environ.items()
         if k != "AI_AGENT" and not k.startswith("PYTHON") and not k.startswith("CLAUDE_METER_")}
    e.update(HOME=c.home, TMPDIR=os.path.join(c.root, "tmp"))
    os.makedirs(e["TMPDIR"], exist_ok=True)
    for k, v in extra.items():
        if v is None:
            e.pop(k, None)
        else:
            e[k] = v
    return e


def paths(c, db="usage"):
    return ["--db", c.db(db), "--settings", c.settings, "--root", c.projects, "--hermes-db", c.state_db,
            "--prices", c.prices, "--model-names", c.names]


def prog(c, *a, py=PY, env=None, db="usage", given=True):
    """linux/claude-meter-linux.py (the copy) with every path given. -> (exit code, stdout, stderr)."""
    cmd = [py, "-B", PROG] + list(a) + (paths(c, db) if given else [])
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=c.root, timeout=120,
                       env=env if env is not None else env_b(c))
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def money_b(x):
    """Dollars as the meter writes them, worked out here: $1,234.56; None -> 'no price'."""
    return "no price" if x is None else "$" + format(round(x * 100) / 100.0, ",.2f")


def title_by_hand(h):
    return money_b(h["usd"]) + ("+" if h["unpriced"] else "")


def put_settings(c, **change):
    with open(c.settings, encoding="utf-8") as f:
        s = json.load(f)
    s.update(change)
    with open(c.settings, "w", encoding="utf-8") as f:
        json.dump(s, f)


def plugin_constant(name):
    """A top level constant of the plugin, read with ast (also from a tuple assignment A, B = 1, 2)."""
    tree = ast.parse(script_text(os.path.join(REPO, PLUGIN_REL)))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == name:
                    return ast.literal_eval(node.value)
                if isinstance(t, ast.Tuple) and isinstance(node.value, ast.Tuple):
                    for k, v in zip(t.elts, node.value.elts):
                        if isinstance(k, ast.Name) and k.id == name:
                            return ast.literal_eval(v)
    return None


def processes():
    """-> [(pid, ppid, command)] of every process (ps works the same on macOS and Linux)."""
    r = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,command="], stdout=subprocess.PIPE, env=ENV, timeout=30)
    out = []
    for l in r.stdout.decode("utf-8", "replace").splitlines():
        f = l.split(None, 2)
        if len(f) == 3 and f[0].isdigit() and f[1].isdigit():
            out.append((int(f[0]), int(f[1]), f[2]))
    return out


def left_behind(folder):
    return [p for p in processes() if folder in p[2] and p[0] != os.getpid()]


START_KINDS = ("the counter [sys.executable, <plugin>.SCRIPT, ...]",
               "this program's own count-once [sys.executable, PROGRAM, \"count-once\", ...]")


def start_check(label, tree, ptree):
    """Every program linux/claude-meter-linux.py (tree) may start is one of exactly two kinds (START_KINDS): the
    counter, with the plugin's (ptree) SCRIPT = os.path.join(HERE, "usage_check.py"), or itself as count-once, with
    PROGRAM = os.path.abspath(__file__) assigned once, at the top. Anything else fails."""
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    bad, calls = [], []

    def is_attr(e, owner, name):
        return isinstance(e, ast.Attribute) and e.attr == name and isinstance(e.value, ast.Name) and \
            (owner is None or e.value.id == owner)

    def kind(e):
        """-> 0 (the counter), 1 (count-once) or None, for the leftmost list of an addition."""
        while isinstance(e, ast.BinOp) and isinstance(e.op, ast.Add):
            e = e.left
        if not (isinstance(e, ast.List) and len(e.elts) >= 2 and is_attr(e.elts[0], "sys", "executable")):
            return None
        if is_attr(e.elts[1], None, "SCRIPT"):
            return 0
        if isinstance(e.elts[1], ast.Name) and e.elts[1].id == "PROGRAM" and len(e.elts) >= 3 and \
                isinstance(e.elts[2], ast.Constant) and e.elts[2].value == "count-once":
            return 1
        return None

    def traced(arg):
        """-> (set of kinds, how) or (None, how) when a command is not one of the two kinds."""
        if isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name) and arg.func.id in funcs:
            rets = [n.value for n in ast.walk(funcs[arg.func.id]) if isinstance(n, ast.Return)]
            kinds = [kind(r) if r is not None else None for r in rets]
            return (set(kinds) if kinds and None not in kinds else None), arg.func.id
        k = kind(arg)
        return ({k} if k is not None else None), "a list"

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            bad.append((node.lineno, "from subprocess import (calls not traceable)"))
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)):
            continue
        mod, fn = node.func.value.id, node.func.attr
        if mod == "os" and (fn in RUN_FUNCS or fn.startswith("exec") or fn.startswith("spawn")):
            bad.append((node.lineno, "os.%s starts a program" % fn))
        if mod != "subprocess" or fn in ("TimeoutExpired",):
            continue
        arg = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "args"), None)
        shell = any(k.arg == "shell" for k in node.keywords)
        kinds, how = traced(arg) if arg is not None else (None, "?")
        calls.append((node.lineno, fn, how, kinds))
        if kinds is None or shell:
            bad.append((node.lineno, "subprocess.%s(%s) is neither of the two allowed commands%s" % (
                fn, how, " (shell=)" if shell else "")))
    for line, fn, how, kinds in calls:
        info("line %d subprocess.%s(%s): %s" % (line, fn, how, "; ".join(START_KINDS[k] for k in sorted(kinds))
                                                if kinds is not None else "NOT one of the two allowed commands"))
    script_def = [n for n in ptree.body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "SCRIPT"
                                                                             for t in n.targets)]
    script_ok = len(script_def) == 1 and ast.dump(script_def[0].value) == ast.dump(
        ast.parse('os.path.join(HERE, "usage_check.py")', mode="eval").body)
    prog_defs = [n for n in ast.walk(tree) if isinstance(n, (ast.Assign, ast.AugAssign, ast.AnnAssign)) and any(
        isinstance(t, ast.Name) and t.id == "PROGRAM" for t in (n.targets if isinstance(n, ast.Assign) else [n.target]))]
    prog_ok = len(prog_defs) == 1 and prog_defs[0] in tree.body and isinstance(prog_defs[0], ast.Assign) and \
        ast.dump(prog_defs[0].value) == ast.dump(ast.parse("os.path.abspath(__file__)", mode="eval").body)
    used = set().union(*[k for _, _, _, k in calls if k is not None]) if calls else set()
    info("how: every subprocess.<any>(cmd) call is found with ast; cmd must be a list starting [sys.executable, "
         "X.SCRIPT, ...] or [sys.executable, PROGRAM, \"count-once\", ...] (+ ...), or a call of a function of this "
         "file all of whose return values are such lists; the plugin's SCRIPT must be os.path.join(HERE, "
         "\"usage_check.py\"); PROGRAM must be assigned once, at the top, os.path.abspath(__file__); os.system / popen "
         "/ exec* / spawn* / fork, shell= and 'from subprocess import' are not allowed")
    ok("%s the only programs started are the two allowed kinds: %s (%d subprocess call(s); kinds used: %s); SCRIPT is "
       "the plugin's os.path.join(HERE, \"usage_check.py\"), PROGRAM is os.path.abspath(__file__)" % (
           label, " and ".join(START_KINDS), len(calls), ", ".join(START_KINDS[k].split(" [")[0] for k in sorted(used))),
       not bad and calls and script_ok and (prog_ok or 1 not in used), (bad, script_ok, prog_ok))
    return not bad and calls and script_ok and (prog_ok or 1 not in used)


def b1_static():
    print("\nB1 static scan of linux/claude-meter-linux.py")
    path = os.path.join(REPO, PROG_REL)
    text = script_text(path)
    tree = ast.parse(text)
    ok("B1 the first line is #!/usr/bin/env python3", text.split("\n", 1)[0] == "#!/usr/bin/env python3",
       text.split("\n", 1)[0])
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            mods.add("." * node.level + (node.module or ""))
    info("modules imported: " + ", ".join(sorted(mods)))
    ok("B1 every imported module is a standard module that exists on Linux and macOS (no network module)",
       mods <= B_ALLOWED, "not allowed: %s" % sorted(mods - B_ALLOWED))
    ptree = ast.parse(script_text(os.path.join(REPO, PLUGIN_REL)))
    pmods = set()
    for node in ptree.body:                              # what loading the plugin imports (top level only)
        if isinstance(node, ast.Import):
            pmods.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            pmods.add(node.module or "")
    info("modules the plugin imports when it is loaded: " + ", ".join(sorted(pmods)))
    ok("B1 loading the plugin imports only standard modules that exist on Linux", pmods <= ALLOWED_MODULES,
       sorted(pmods - ALLOWED_MODULES))
    main_guard = [n for n in ptree.body if isinstance(n, ast.If) and "__main__" in ast.dump(n.test)]
    top_calls = [n.lineno for n in ptree.body if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)]
    ok("B1 the plugin calls main() only under if __name__ == '__main__' (no other call statement at its top level)",
       len(main_guard) == 1 and "main" in ast.dump(main_guard[0]) and not top_calls, (main_guard, top_calls))

    found = [(line, w) for line, s in code_tokens(text, tree) for w in MAC_WORDS + ["SwiftBar.app"] if w in s]
    ok("B1 no macOS-only word in the code (comments and docstrings left out)", not found, sorted(set(found)))

    start_check("B1", tree, ptree)
    used = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "plugin":
            used.add(node.attr)
    info("used of the plugin: " + ", ".join(sorted(used)))
    ok("B1 of the plugin only text, settings and constants are used: never main(), start(), stop() or show()",
       used <= PLUGIN_USE and not used & {"main", "start", "stop", "show"}, sorted(used - PLUGIN_USE))
    ok("B1 sys.dont_write_bytecode = True comes before the plugin is loaded (exec_module)",
       "sys.dont_write_bytecode = True" in text and text.index("sys.dont_write_bytecode = True") <
       text.index("exec_module"))


def copy_code():
    """The code the program needs, copied to test_tmp/linux/B/code (never the database or settings.json)."""
    os.makedirs(CODE)
    shutil.copy2(os.path.join(REPO, "usage_check.py"), CODE)
    shutil.copy2(os.path.join(REPO, "settings.example.json"), CODE)
    for d in ("plugin", "linux"):
        shutil.copytree(os.path.join(REPO, d), os.path.join(CODE, d), ignore=shutil.ignore_patterns("__pycache__"))
    return tree_paths(CODE)


def b2_no_files(code_files, case):
    print("\nB2 loading the plugin leaves no plugin/__pycache__; status writes nothing outside the case folder")
    info("code copy: " + ", ".join(sorted(code_files)))
    before_b = tree_paths(os.path.join(TMP, "B"), skip_dirs=(os.path.relpath(case.root, os.path.join(TMP, "B")),))
    before = outside_snapshot()
    code, out, err = prog(case, "status")
    ok("B2 status ran (exit 0)", code == 0, (code, out, err))
    ok("B2 the copy's plugin/ holds only claude-meter.py after status",
       sorted(os.listdir(os.path.join(CODE, "plugin"))) == ["claude-meter.py"], os.listdir(os.path.join(CODE, "plugin")))
    after_b = tree_paths(os.path.join(TMP, "B"), skip_dirs=(os.path.relpath(case.root, os.path.join(TMP, "B")),))
    ok("B2 status created no file outside the case folder (test_tmp/linux/B, the code copy included)",
       after_b == before_b, sorted(after_b ^ before_b))
    check_outside("B2 status created nothing in the project folder or at the top of the real home", before)


def lines_of(out):
    return out.rstrip("\n").split("\n")


def b3_status():
    print("\nB3 the figures: status --json, --short and the long text on the fixture home")
    c, twin = Case("B", "b3"), Case("B", "b3_twin")
    h = hand_figures(c)
    info("fixture: unpriced %s (so the total is incomplete), by hand $%.6f" % (h["unpriced"], h["usd"]))
    code, out, err = prog(c, "status", "--json")
    d = None
    try:
        d = json.loads(out)
    except ValueError:
        pass
    code2, d2, err2 = twin.status()
    ok("B3 status --json: exit 0, one line, the same JSON line as usage_check.py --status on an identical case "
       "(apart from time and hours_left)", code == 0 and out.count("\n") == 1 and d is not None and d2 is not None
       and stable(d) == stable(d2), (code, out, err, d2, err2))
    diff = figures_differ(d or {}, h)
    ok("B3 status --json: the figures equal the sums worked out by hand", d is not None and not diff, diff)
    want = title_by_hand(h)
    code, out, err = prog(c, "status", "--short")
    ok("B3 status --short = %r (the sum by hand, + for the model without a price), exit 0" % want,
       code == 0 and out == want + "\n" and bool(h["unpriced"]) and want.endswith("+"), (code, out, err))

    full = Case("B", "b3_complete")
    with open(full.prices, "a", encoding="utf-8") as f:   # a made-up price for the made-up model, in the copy only
        f.write("test-model-nameless,1,1.25,2,0.1,5,yes,2026-12-18,made up for this test only\n")
    hf = hand_figures(full)
    code, out, err = prog(full, "status", "--short")
    ok("B3 a copy of the fixture prices with a price for test-model-nameless: complete, status --short = %r "
       "(no +), exit 0" % title_by_hand(hf), code == 0 and not hf["unpriced"] and out == title_by_hand(hf) + "\n"
       and "+" not in out, (code, out, err, hf["unpriced"]))

    code, out, err = prog(c, "status")
    v = lines_of(out)
    info("status (long), %d lines" % len(v))
    ok("B3 status: exit 0, first line %r, then an empty line" % (want + "  this week at API prices"),
       code == 0 and len(v) > 2 and v[0] == want + "  this week at API prices" and v[1] == "", (code, v[:3], err))
    if d:
        expect = ["Today " + money_b(d["usd_today"]), "This week " + money_b(d["usd"]) + " (since ",
                  "Hours left in the week: ", "Claude Code " + money_b(d["usd_claude_code"]),
                  "Hermes " + money_b(d["usd_hermes"]), "Main sessions " + money_b(d["usd_main"]),
                  "Subagents " + money_b(d["usd_subagents"]), "By model"]
        expect += ["%s, %s, %s: %s" % ("Claude Code" if m["source"] == "claude_code" else "Hermes",
                                       "subagents" if m["side"] == "subagent" else "main", m["model"], money_b(m["usd"]))
                   for m in d["by_model"]]
        expect += ["Input " + money_b(d["usd_input"]), "Cache write " + money_b(d["usd_cache_write"]),
                   "Cache read " + money_b(d["usd_cache_read"]), "Output " + money_b(d["usd_output"]),
                   "Prices read on " + str(d["prices_read_on"]), "Last check: "]
        at, missing = 0, []
        for e in expect:
            i = next((j for j in range(at, len(v)) if v[j] == e or (e.endswith((" (since ", ": ")) and v[j].startswith(e))
                      or (e.startswith("Prices read on") and v[j].startswith(e))), None)
            if i is None:
                missing.append(e)
            else:
                at = i + 1
        ok("B3 status: in this order the lines Today / This week / Hours left / Claude Code / Hermes / Main sessions / "
           "Subagents / By model / one per model (%d) / Input / Cache write / Cache read / Output / Prices read on / "
           "Last check, dollar figures equal to the JSON line's" % len(d["by_model"]), not missing,
           "missing or out of order: %s\n%s" % (missing, "\n".join(v)))
    bad = [l for l in v if any(s in l for s in SWIFTBAR)]
    ok("B3 status: no line holds SwiftBar syntax (%s)" % ", ".join(repr(s) for s in SWIFTBAR), not bad, bad)
    ok("B3 status: no line says Mac", not any("Mac" in l for l in v), [l for l in v if "Mac" in l])
    ok("B3 status: no two empty lines in a row, none at the end", "" not in [a for a, b in zip(v, v[1:]) if a == b]
       and v[-1] != "", v)

    env = env_b(c, CLAUDE_METER_DB=c.db("by_env"), CLAUDE_METER_SETTINGS=c.settings, CLAUDE_METER_ROOT=c.projects,
                CLAUDE_METER_HERMES_DB=c.state_db, CLAUDE_METER_PRICES=c.prices, CLAUDE_METER_MODEL_NAMES=c.names)
    code, out, err = prog(c, "status", "--short", env=env, given=False)
    ok("B3 the same paths given only as CLAUDE_METER_* variables: status --short = %r" % want,
       code == 0 and out == want + "\n" and os.path.exists(c.db("by_env")), (code, out, err))
    env["CLAUDE_METER_PRICES"] = os.path.join(c.root, "no_such_prices.csv")
    code, out, err = prog(c, "status", "--short", "--prices", c.prices, env=env, given=False)
    ok("B3 an option wins over a variable: CLAUDE_METER_PRICES names a missing file, --prices the right one: %r" % want,
       code == 0 and out == want + "\n", (code, out, err))
    return c, h


def b4_sources():
    print("\nB4 sources switched off, not found, switched with set-source")
    c = Case("B", "b4_off")
    put_settings(c, sources={"claude_code": True, "hermes": False})
    code, out, err = prog(c, "status")
    v = lines_of(out)
    ok("B4 Hermes switched off in the settings: exit 0, no line starting with Hermes, the Claude Code line there",
       code == 0 and not any(l.startswith("Hermes") for l in v) and any(l.startswith("Claude Code $") for l in v),
       (code, v, err))
    put_settings(c, sources={"claude_code": False, "hermes": False})
    code, out, err = prog(c, "status")
    v = lines_of(out)
    hint = [l for l in v if l.startswith("No source is switched on")]
    ok("B4 both off: $0.00, the line 'No source is switched on' points at set-source, not at the Mac's tick boxes",
       code == 0 and v[0].startswith("$0.00  ") and len(hint) == 1 and "set-source" in hint[0]
       and "below" not in hint[0] and "tick" not in hint[0], (code, v, err))

    c = Case("B", "b4_no_hermes", hermes=False)
    code, out, err = prog(c, "status")
    v = lines_of(out)
    ok("B4 a home without ~/.hermes: exit 0, the line 'Hermes: not found on this computer'",
       code == 0 and "Hermes: not found on this computer" in v, (code, v, err))

    c = Case("B", "b4_empty", claude=False, hermes=False)
    code, out, err = prog(c, "status")
    v = lines_of(out)
    code2, out2, _ = prog(c, "status", "--short", db="short")
    ok("B4 a home with nothing: exit 0, $0.00, both 'not found on this computer' lines",
       code == 0 and code2 == 0 and out2 == "$0.00\n" and v[0] == "$0.00  this week at API prices"
       and "Claude Code: not found on this computer" in v and "Hermes: not found on this computer" in v,
       (code, v, out2, err))

    c = Case("B", "b4_set")
    put_settings(c, my_own_key="kept as it is")
    with open(c.settings, encoding="utf-8") as f:
        before = json.load(f)
    code, out, err = prog(c, "set-source", "hermes", "off")
    with open(c.settings, encoding="utf-8") as f:
        s = json.load(f)
    others = {k: v for k, v in s.items() if k != "sources"} == {k: v for k, v in before.items() if k != "sources"}
    ok("B4 set-source hermes off: exit 0, sources hermes false, claude_code true, every other key kept",
       code == 0 and s["sources"] == {"claude_code": True, "hermes": False} and others, (code, out, err, s))
    code, out, err = prog(c, "status")
    v = lines_of(out)
    ok("B4 then status: no Hermes line", code == 0 and not any(l.startswith("Hermes") for l in v), (code, v, err))
    code, out, err = prog(c, "set-source", "hermes", "on")
    with open(c.settings, encoding="utf-8") as f:
        s = json.load(f)
    code2, out2, err2 = prog(c, "status")
    v = lines_of(out2)
    ok("B4 set-source hermes on: exit 0, the line 'Hermes $0.05' is back, every other key kept",
       code == 0 and code2 == 0 and s["sources"] == {"claude_code": True, "hermes": True}
       and {k: x for k, x in s.items() if k != "sources"} == {k: x for k, x in before.items() if k != "sources"}
       and "Hermes $0.05" in v, (code, s, v, err, err2))
    raw = open(c.settings, "rb").read()
    results = []
    for wrong in (["herms", "off"], ["hermes", "maybe"], ["hermes"]):
        code, out, err = prog(c, "set-source", *wrong)
        results.append((wrong, code, err.strip().split("\n")[-1]))
    ok("B4 set-source with a wrong name, a wrong state or a missing state: exit 2 each, settings file unchanged",
       all(r[1] == 2 for r in results) and open(c.settings, "rb").read() == raw, results)


def b5_problems():
    print("\nB5 problems: no duckdb anywhere")
    help_text, _ = script_constant("DUCKDB_HELP")
    empty = os.path.join(TMP, "B", "empty_path")
    os.makedirs(empty, exist_ok=True)
    elsewhere = [p for p in duckdb_places() if not p.startswith("~/") and os.path.isfile(p) and os.access(p, os.X_OK)]
    if elsewhere:
        skip("B5 no duckdb: status exits 1 with the warning sign",
             "a duckdb program exists at %s (outside the home), so a made-up home cannot hide it" % elsewhere)
        return
    c = Case("B", "b5", duckdb_path="")
    env = env_b(c, PATH=empty)
    code, out, err = prog(c, "status", env=env)
    v = lines_of(out)
    ok("B5 status: exit 1, the title '%s$-.--', the line 'Meter problem: %s'" % (WARN_SIGN, help_text[:40] + "..."),
       code == 1 and v[0] == WARN_SIGN + "$-.--  this week at API prices"
       and any(l.startswith("Meter problem: duckdb program not found") for l in v)
       and ("Meter problem: " + help_text)[:200] in v, (code, v, err))
    bad = [l for l in v if any(s in l for s in SWIFTBAR)]
    ok("B5 status: no line holds SwiftBar syntax", not bad, bad)
    code, out, err = prog(c, "status", "--short", env=env)
    ok("B5 status --short: exit 1, one line '%s$-.--'" % WARN_SIGN, code == 1 and out == WARN_SIGN + "$-.--\n",
       (code, out, err))
    code, out, err = prog(c, "status", "--json", env=env)
    try:
        d = json.loads(out)
    except ValueError:
        d = None
    ok("B5 status --json: exit 1, the counter's line with ok false and the error DUCKDB_HELP",
       code == 1 and d is not None and d["ok"] is False and d["error"] == help_text, (code, out, err))


class Watch:
    """claude-meter-linux.py watch with standard output a pipe; its lines are read as they come."""
    def __init__(self, c, interval="0.5"):
        self.c = c
        self.err = open(os.path.join(c.root, "watch_stderr.txt"), "ab")
        self.p = subprocess.Popen([PY, "-B", PROG, "watch"] + paths(c) + ["--interval", interval],
                                  stdout=subprocess.PIPE, stderr=self.err, stdin=subprocess.DEVNULL, cwd=c.root,
                                  env=env_b(c))
        self.buf, self.lines = b"", []

    def until(self, test, seconds):
        """-> the first new line for which test(line) is true, or None after the seconds."""
        end = time.time() + seconds
        while time.time() < end:
            for i, l in enumerate(self.lines):
                if test(l):
                    del self.lines[:i + 1]
                    return l
            self.lines = []
            r, _, _ = select.select([self.p.stdout], [], [], 0.2)
            if r:
                chunk = os.read(self.p.stdout.fileno(), 65536)
                if not chunk:
                    return None
                self.buf += chunk
                done, _, self.buf = self.buf.rpartition(b"\n")
                if done:
                    self.lines += done.decode("utf-8", "replace").split("\n")
                    self.all = getattr(self, "all", []) + done.decode("utf-8", "replace").split("\n")
        return None

    def children(self):
        return [p for p in processes() if p[1] == self.p.pid and "usage_check.py" in p[2]]

    def end(self, sig):
        """Send sig to the program only; -> (exit code or None, seconds)."""
        t = time.time()
        self.p.send_signal(sig)
        try:
            code = self.p.wait(5)
        except subprocess.TimeoutExpired:
            code = None
        return code, time.time() - t

    def cleanup(self):
        """Only processes this test started (their command line holds the case folder)."""
        if self.p.poll() is None:
            self.p.kill()
            self.p.wait()
        for pid, _, _ in left_behind(self.c.root):
            try:
                os.kill(pid, 9)
            except OSError:
                pass
        self.p.stdout.close()
        self.err.close()


def title_of(line):
    f = line.split("  ")
    return f[1] if len(f) >= 3 and len(f[0]) == 8 and f[0][2] == ":" and f[2].startswith("today ") else None


def b6_watch():
    print("\nB6 watch: lines as the figure changes, stopping, a counter that dies")
    restart = plugin_constant("RESTART_SECONDS")
    c = Case("B", "b6")
    want = title_by_hand(hand_figures(c))
    w = Watch(c)
    try:
        t = time.time()
        first = w.until(lambda l: title_of(l) == want, 20)
        ok("B6 within 20 s a line 'HH:MM:SS  %s  today $..' (%.1f s): %r" % (want, time.time() - t, first),
           first is not None, getattr(w, "all", []))
        transcript = os.path.join(c.projects, "-made-up-project", "aaaaaaaa-0000-4000-8000-000000000001.jsonl")
        with open(transcript, encoding="utf-8") as f:   # a second step: one more response, a fixture line copied
            a3 = [l for l in f if '"msg_fixture_A3"' in l][0]
        with open(transcript, "a", encoding="utf-8") as f:
            f.write(a3.replace('"msg_fixture_A3"', '"msg_fixture_B6"'))
        higher = title_by_hand(hand_figures(c))
        t = time.time()
        line = w.until(lambda l: title_of(l) == higher, 15)
        ok("B6 one more response (msg_fixture_A3's line with a new message id, +$0.05): within 15 s a line with %s "
           "(%.1f s): %r" % (higher, time.time() - t, line), line is not None and higher != want, getattr(w, "all", []))
        kids = w.children()
        code, secs = w.end(signal.SIGTERM)
        time.sleep(0.3)
        left = left_behind(c.root)
        ok("B6 SIGTERM: exit 0 within 5 s (%.1f s); its counter (pid %s) and every process of the case are gone"
           % (secs, [k[0] for k in kids]), code == 0 and len(kids) == 1 and not left, (code, kids, left))
    finally:
        w.cleanup()

    for sig, name in ((signal.SIGINT, "SIGINT (Ctrl-C)"), (signal.SIGHUP, "SIGHUP (terminal closed)")):
        w = Watch(c)
        try:
            first = w.until(lambda l: title_of(l) is not None and not l.split("  ")[1].startswith(WARN_SIGN), 20)
            kids = w.children()
            code, secs = w.end(sig)
            time.sleep(0.3)
            left = left_behind(c.root)
            ok("B6 %s: exit 0 within 5 s (%.1f s), nothing left (first line %r)" % (name, secs, first),
               first is not None and code == 0 and len(kids) == 1 and not left, (code, kids, left))
        finally:
            w.cleanup()

    # the parent gone: sh starts the program in the background, waits 3 s (the program has started and read its
    # parent's id), then exits. A parent that exits before the program has even started cannot be noticed.
    out_file = os.path.join(c.root, "orphan_out.txt")
    cmd = " ".join("'%s'" % x for x in [PY, "-B", PROG, "watch"] + paths(c) + ["--interval", "0.5"])
    r = subprocess.run(["/bin/sh", "-c", "%s > '%s' 2>&1 < /dev/null & echo $!; sleep 3" % (cmd, out_file)],
                       stdout=subprocess.PIPE, cwd=c.root, env=env_b(c), timeout=30)
    pid = int(r.stdout.decode().strip() or 0)
    with open(out_file, encoding="utf-8", errors="replace") as f:
        started = [l for l in f.read().split("\n") if title_of(l)]
    ok("B6 started by sh: a line with a figure within the 3 s sh lived (%r)" % started[:1], bool(started), started)
    t, mine = time.time(), []
    while time.time() - t < 10:
        mine = [p for p in processes() if p[0] == pid or p[1] == pid]
        if not mine:
            break
        time.sleep(0.3)
    left = left_behind(c.root)
    with open(out_file, encoding="utf-8", errors="replace") as f:
        said = f.read().strip().split("\n")
    ok("B6 the program's parent gone (started by sh, which exited): it stops by itself within 10 s (%.1f s), its "
       "counter too, nothing left" % (time.time() - t), pid > 0 and not mine and not left, (pid, mine, left, said))
    for p in left:
        try:
            os.kill(p[0], 9)
        except OSError:
            pass

    # a terminal: one line rewritten in place (carriage return, clear to end of line), no new lines
    try:
        import pty
        master, slave = pty.openpty()
    except (ImportError, OSError) as e:
        skip("B6 watch on a terminal rewrites one line", "no pseudo-terminal here: %s" % e)
    else:
        p = subprocess.Popen([PY, "-B", PROG, "watch"] + paths(c) + ["--interval", "0.5"], stdout=slave,
                             stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, cwd=c.root, env=env_b(c))
        # the test keeps its end of the terminal open until it has read everything: on macOS what is still
        # waiting to be read is dropped once the last program holding the terminal side closes it
        got, t = b"", time.time()
        try:
            while time.time() - t < 20 and b"$0.26+" not in got.split(b"\r")[-1]:
                r, _, _ = select.select([master], [], [], 0.2)
                if r:
                    try:
                        got += os.read(master, 65536)
                    except OSError:
                        break
            before_end = got
            p.send_signal(signal.SIGTERM)
            code = p.wait(5)
            while True:
                r, _, _ = select.select([master], [], [], 0.3)
                if not r:
                    break
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                got += chunk
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
            os.close(master)
            os.close(slave)
        parts = before_end.split(b"\r")
        ok("B6 watch on a terminal: the line is rewritten in place (%d carriage returns, each part ends with "
           "clear-to-end-of-line, no new line until the end), the last figure $0.26+, exit 0 on SIGTERM, then one "
           "new line" % before_end.count(b"\r"), code == 0 and before_end.count(b"\r") >= 2 and b"\n" not in before_end
           and all(x.endswith(b"\x1b[K") for x in parts[1:]) and b"$0.26+  today $" in parts[-1]
           and got[len(before_end):].replace(b"\r", b"") == b"\n" and not left_behind(c.root),
           (code, got[-400:]))

    w = Watch(c)
    try:
        first = w.until(lambda l: title_of(l) is not None and not l.split("  ")[1].startswith(WARN_SIGN), 20)
        kids = w.children()
        if not ok("B6 one counter running as the program's child", first is not None and len(kids) == 1, kids):
            return
        os.kill(kids[0][0], signal.SIGKILL)               # the test's grandchild, the counter only
        said = w.until(lambda l: "the counter stopped" in l, 10)
        ok("B6 counter killed: the program says so: %r" % said, said is not None and WARN_SIGN in said,
           getattr(w, "all", []))
        t, new = time.time(), []
        while time.time() - t < restart + 10 and not new:
            new = [k for k in w.children() if k[0] != kids[0][0]]
            time.sleep(0.3)
        back = w.until(lambda l: title_of(l) is not None and not l.split("  ")[1].startswith(WARN_SIGN), 15)
        ok("B6 a new counter (pid %s) within RESTART_SECONDS + 10 = %s s (after %.1f s), then a fresh figure %r"
           % ([k[0] for k in new], restart + 10, time.time() - t, back), len(new) == 1 and back is not None,
           (new, getattr(w, "all", [])))
        code, secs = w.end(signal.SIGTERM)
        time.sleep(0.3)
        left = left_behind(c.root)
        ok("B6 then SIGTERM: exit 0 within 5 s, nothing left", code == 0 and not left, (code, left))
    finally:
        w.cleanup()
    info("lines of the last watch: " + " / ".join(l for l in getattr(w, "all", []) if l)[:600])


def b7_pythons(c, h):
    print("\nB7 status --short under every Python found")
    pys = other_pythons()
    info("Pythons found: " + "; ".join("%s (%s)" % p for p in pys))
    want = title_by_hand(h)
    for i, (p, ver) in enumerate(pys):
        code, out, err = prog(c, "status", "--short", py=p, db="b7_%d" % i)
        ok("B7 %s (Python %s): status --short = %r, exit 0" % (p, ver, want), code == 0 and out == want + "\n",
           (code, out, err))


def part_b():
    if not DUCKDB:
        ok("B the duckdb program was found (search order of usage_check.py)", False, "not found")
        return
    before = outside_snapshot()
    b1_static()
    files = copy_code()
    b2_no_files(files, Case("B", "b2"))
    c, h = b3_status()
    b4_sources()
    b5_problems()
    b6_watch()
    b7_pythons(c, h)
    ok("B2 at the end of part B the code copy holds only what was copied (plugin/ only claude-meter.py, no "
       "__pycache__, no database, no settings.json)", tree_paths(CODE) == files, sorted(tree_paths(CODE) ^ files))
    left = left_behind(os.path.join(TMP, "B"))
    ok("B no process of part B is left", not left, left)
    check_outside("B nothing was created outside test_tmp/linux by part B", before)


# ---------------------------------------------------------------- part C: serve, genmon, count-once, print-unit

C_DIR = os.path.join(TMP, "C")
CODE_C = os.path.join(C_DIR, "code")                # the copy of the code every part C run uses
PROG_C = os.path.join(CODE_C, PROG_REL)
HOOK = os.path.join(C_DIR, "hook")                  # sitecustomize.py: notes every Python start (CM_TEST_STARTS)
FAKEBIN = os.path.join(C_DIR, "fakebin")            # a made-up xfce4-terminal (notes a start; never started)
# another program file to test in part C instead of linux/claude-meter-linux.py (a broken copy, to show that the
# checks can fail); the default is the real file
PROGRAM_ENV = "CLAUDE_METER_TEST_PROGRAM"
STATUS_KEYS = {"written_at", "by", "pid", "line"}
COUNTING = "Counting\u2026"
NET_MODULES = {"socket", "ssl", "http", "urllib", "urllib2", "urllib3", "ftplib", "smtplib", "poplib", "imaplib",
               "telnetlib", "nntplib", "xmlrpc", "socketserver", "asyncio", "webbrowser", "requests", "httpx", "mailbox"}
MAC_MODULES = {"objc", "AppKit", "Foundation", "Cocoa", "Quartz", "CoreFoundation", "_scproxy", "Carbon",
               "PyObjCTools", "rumps"}
SYSTEMD_PATH = "/usr/bin:/bin"                     # PATH of a systemd user service (no ~/.local/bin, no shell PATH)
HOOK_CODE = ("import json, os, sys\np = os.environ.get('CM_TEST_STARTS')\nif p:\n    try:\n"
             "        with open(p, 'a') as f:\n"
             "            f.write(json.dumps([os.getpid(), os.getppid(), sys.executable, list(sys.argv)]) + '\\n')\n"
             "    except Exception:\n        pass\n")


def c_setup():
    """The code copy (with the program under test), the start-noting hook, the made-up xfce4-terminal."""
    program = os.environ.get(PROGRAM_ENV) or os.path.join(REPO, PROG_REL)
    os.makedirs(CODE_C)
    shutil.copy2(os.path.join(REPO, "usage_check.py"), CODE_C)
    shutil.copy2(os.path.join(REPO, "settings.example.json"), CODE_C)
    for d in ("plugin", "linux"):
        shutil.copytree(os.path.join(REPO, d), os.path.join(CODE_C, d), ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(program, PROG_C)
    os.makedirs(HOOK)
    with open(os.path.join(HOOK, "sitecustomize.py"), "w", encoding="utf-8") as f:
        f.write(HOOK_CODE)
    os.makedirs(FAKEBIN)
    marker = os.path.join(C_DIR, "terminal_started.txt")
    with open(os.path.join(FAKEBIN, "xfce4-terminal"), "w", encoding="utf-8") as f:
        f.write("#!/bin/sh\necho started >> '%s'\n" % marker)
    os.chmod(os.path.join(FAKEBIN, "xfce4-terminal"), 0o755)
    return program, marker


def env_c(c, starts=None, **extra):
    """env_b, plus no bytecode anywhere (count-once is started without -B) and, with starts, the hook that notes
    every Python start in that file."""
    e = env_b(c, PYTHONDONTWRITEBYTECODE="1", **extra)
    if starts:
        e.update(PYTHONPATH=HOOK, CM_TEST_STARTS=starts)
    return e


def progc(c, *a, py=PY, env=None, st=None, db="usage", given=True, prog=None, timeout=60):
    """The program under test (the copy) with every path and the status file given.
    -> (exit code, stdout, stderr, seconds)."""
    cmd = [py, "-B", prog or PROG_C] + list(a) + (paths(c, db) if given else []) + (["--status-file", st] if st else [])
    t = time.time()
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=c.root, timeout=timeout,
                       env=env if env is not None else env_c(c))
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace"), time.time() - t


def read_json(path):
    try:
        with open(path, "rb") as f:
            return json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError):
        return None


def wait_for(fn, seconds, step=0.1):
    """-> the first true value of fn() within the seconds, or None."""
    end = time.time() + seconds
    while True:
        v = fn()
        if v or time.time() >= end:
            return v or None
        time.sleep(step)


def starts_in(path):
    """-> (counter starts, count-once starts) noted by the hook: [(pid, ppid, sys.executable, argv)]."""
    try:
        with open(path, encoding="utf-8") as f:
            rows = [json.loads(l) for l in f if l.strip()]
    except OSError:
        rows = []
    counter = [r for r in rows if r[3] and r[3][0].endswith("usage_check.py") and "--status" in r[3]]
    once = [r for r in rows if len(r[3]) > 1 and r[3][1] == "count-once"]
    return counter, once


def count_onces(folder):
    return [p for p in processes() if "count-once" in p[2] and folder in p[2]]


def genmon_parts(out):
    """-> (txt, tool, click) unescaped, and the list of what is wrong with the markup (empty when well formed):
    exactly <txt>..</txt>, <tool>..</tool> and an optional <txtclick>..</txtclick>, each closed, no other tag, no
    '<' or '>' inside, every '&' an entity (&amp; &lt; &gt;); no '&' at all in the click command."""
    import re
    m = re.match(r"\A<txt>(.*?)</txt>\n<tool>(.*?)</tool>\n(?:<txtclick>(.*?)</txtclick>\n)?\Z", out, re.S)
    if not m:
        return None, None, None, ["not exactly <txt>, <tool>, optional <txtclick>, each on its own and closed"]
    wrong = []
    for name, v in ((("txt", m.group(1)), ("tool", m.group(2))) + ((("txtclick", m.group(3)),) if m.group(3) else ())):
        if "<" in v or ">" in v:
            wrong.append("%s holds < or >" % name)
        if re.search(r"&(?!amp;|lt;|gt;)", v) or (name == "txtclick" and "&" in v):
            wrong.append("%s holds a bare &" % name)
    unesc = lambda s: s.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&") if s is not None else None
    return unesc(m.group(1)), unesc(m.group(2)), m.group(3), wrong


class Serve:
    """claude-meter-linux.py serve (the copy) on a case, its output in files of the case."""
    n = 0

    def __init__(self, c, st, py=PY, env=None, db="usage", interval="0.5", cmd=None):
        Serve.n += 1
        self.c, self.st = c, st
        self.out = open(os.path.join(c.root, "serve%d_out.txt" % Serve.n), "ab")
        self.err = open(os.path.join(c.root, "serve%d_err.txt" % Serve.n), "ab")
        self.p = subprocess.Popen(cmd or [py, "-B", PROG_C, "serve"] + paths(c, db) + ["--status-file", st,
                                  "--interval", interval], stdout=self.out, stderr=self.err,
                                  stdin=subprocess.DEVNULL, cwd=c.root, env=env if env is not None else env_c(c))

    def wait_file(self, test, seconds):
        def look():
            d = read_json(self.st)
            return d if isinstance(d, dict) and isinstance(d.get("line"), dict) and test(d) else None
        return wait_for(look, seconds)

    def children(self):
        return [p for p in processes() if p[1] == self.p.pid and "usage_check.py" in p[2]]

    def stop(self, sig=signal.SIGTERM):
        t = time.time()
        self.p.send_signal(sig)
        try:
            code = self.p.wait(8)
        except subprocess.TimeoutExpired:
            code = None
        return code, time.time() - t

    def cleanup(self):
        if self.p.poll() is None:
            self.p.kill()
            self.p.wait()
        for pid, _, _ in left_behind(self.c.root):
            try:
                os.kill(pid, 9)
            except OSError:
                pass
        self.out.close()
        self.err.close()


def add_response(c, new_id, model=None, name="aaaaaaaa-0000-4000-8000-000000000001.jsonl"):
    """One more response: msg_fixture_A3's line copied with a new message id (and another model if given)."""
    transcript = os.path.join(c.projects, "-made-up-project", "aaaaaaaa-0000-4000-8000-000000000001.jsonl")
    with open(transcript, encoding="utf-8") as f:
        a3 = [l for l in f if '"msg_fixture_A3"' in l][0]
    j = json.loads(a3)
    j["message"]["id"] = new_id
    if model:
        j["message"]["model"] = model
    with open(os.path.join(c.projects, "-made-up-project", name), "a", encoding="utf-8") as f:
        f.write(json.dumps(j) + "\n")


def executable_of(py):
    r = subprocess.run([py, "-B", "-c", "import sys; print(sys.executable)"], stdout=subprocess.PIPE, env=ENV,
                       timeout=60)
    return r.stdout.decode().strip()


def write_status_by_hand(path, written_at, by, pid, line):
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps({"written_at": written_at, "by": by, "pid": pid, "line": line}) + "\n")


def folder_state(folder):
    """-> {name: (size, mtime_ns)} of a folder (what genmon must leave as it is)."""
    out = {}
    for n in os.listdir(folder):
        st = os.stat(os.path.join(folder, n))
        out[n] = (st.st_size, st.st_mtime_ns)
    return out


def c1_static(program):
    print("\nC1 static scan of the program under test (%s)" % program)
    text = script_text(program)
    tree = ast.parse(text)
    ptree = ast.parse(script_text(os.path.join(REPO, PLUGIN_REL)))
    start_check("C1", tree, ptree)
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            mods.add(node.module or "")
    top = {m.split(".")[0] for m in mods}
    ok("C1 no network module (%s) and no macOS-only module (%s) is imported; every module is a standard one that "
       "exists on Linux and macOS" % (", ".join(sorted(NET_MODULES)), ", ".join(sorted(MAC_MODULES))),
       not top & NET_MODULES and not top & MAC_MODULES and mods <= B_ALLOWED,
       (sorted(top & NET_MODULES), sorted(top & MAC_MODULES), sorted(mods - B_ALLOWED)))
    info("fcntl (flock: the .lock and .count.lock files) and select (reading the counter's lines) exist on Linux and "
         "macOS but not on Windows; imported here: fcntl %s, select %s" % ("fcntl" in mods, "select" in mods))


def c2_serve():
    print("\nC2 serve: the background counter and its status file")
    c, twin = Case("C", "c2"), Case("C", "c2_twin")
    folder = os.path.join(c.root, "status")
    os.makedirs(folder)
    st = os.path.join(folder, "status.json")
    h = hand_figures(c)
    s = Serve(c, st)
    try:
        d = s.wait_file(lambda x: x["line"].get("ok") is True, 30)
        if not ok("C2 within 30 s serve wrote the status file with a line ok true", d is not None,
                  open(s.err.name, "rb").read()[-500:]):
            return
        code2, d2, err2 = twin.status()
        ok("C2 the file is one JSON object with exactly the keys written_at, by, pid, line; by 'serve'; pid the serve "
           "process (%d); written_at within 30 s of now" % s.p.pid, set(d) == STATUS_KEYS and d["by"] == "serve"
           and d["pid"] == s.p.pid and abs(time.time() - d["written_at"]) < 30, d)
        ok("C2 line usd %r = usage_check.py --status on an identical case %r = the sum by hand %.6f (numbers, "
           "within 1e-6)" % (d["line"]["usd"], d2 and d2.get("usd"), h["usd"]),
           d2 is not None and near(d["line"]["usd"], d2["usd"], 1e-6) and near(d["line"]["usd"], h["usd"], 1e-6),
           (d2, err2))
        add_response(c, "msg_fixture_C2")
        step = hand_figures(c)["usd"] - h["usd"]
        d3 = s.wait_file(lambda x: x["line"].get("usd") is not None and x["line"]["usd"] > d["line"]["usd"] + 1e-9, 15)
        ok("C2 one more response (msg_fixture_A3's line, new id): within 15 s usd goes up by %.6f (by hand) to %r; "
           "written_at newer" % (step, d3 and d3["line"]["usd"]), d3 is not None and step > 0 and near(
               d3["line"]["usd"] - d["line"]["usd"], step, 1e-6) and d3["written_at"] > d["written_at"], d3)
        # 200 fast reads while serve rewrites the file: a response is added every 0.5 s during the reads
        bad, seen, n, next_add = [], set(), 0, time.time()
        for i in range(200):
            if time.time() >= next_add and n < 8:
                n += 1
                add_response(c, "msg_fixture_C2_%d" % n)
                next_add += 0.5
            raw = b""
            try:
                with open(st, "rb") as f:
                    raw = f.read()
                j = json.loads(raw.decode("utf-8"))
                if not isinstance(j, dict) or set(j) != STATUS_KEYS or not isinstance(j["line"], dict):
                    bad.append(raw[:80])
                else:
                    seen.add(j["written_at"])
            except (OSError, ValueError) as e:
                bad.append("%s %r" % (type(e).__name__, raw[:80]))
            time.sleep(0.02)
        ok("C2 200 fast reads while the file was rewritten (%d responses added): never missing, never half written; "
           "%d different written_at seen" % (n, len(seen)), not bad and len(seen) >= 3, (bad[:5], len(seen)))
        code, out, err, secs = progc(c, "serve", "--interval", "0.5", st=st, timeout=30)
        d4 = read_json(st)
        ok("C2 a second serve on the same status file: exit 1 within %.1f s, it names %s.lock; the first serve's file "
           "stays (by serve, pid %d)" % (secs, os.path.basename(st), s.p.pid), code == 1 and st + ".lock" in err
           and d4 is not None and d4["by"] == "serve" and d4["pid"] == s.p.pid, (code, out, err))
        kids = s.children()
        code, secs = s.stop(signal.SIGTERM)
        time.sleep(0.3)
        left = left_behind(c.root)
        ok("C2 SIGTERM: exit 0 within %.1f s; the status file and its .tmp are gone; its counter (pid %s) and every "
           "process of the case are gone" % (secs, [k[0] for k in kids]), code == 0 and len(kids) == 1
           and not os.path.exists(st) and not os.path.exists(st + ".tmp") and not left, (code, kids, left,
                                                                                       os.listdir(folder)))
    finally:
        s.cleanup()

    # the parent gone: sh starts serve in the background and exits after 1 s
    out_file = os.path.join(c.root, "orphan_out.txt")
    cmd = " ".join("'%s'" % x for x in [PY, "-B", PROG_C, "serve"] + paths(c) + ["--status-file", st,
                                                                              "--interval", "0.5"])
    r = subprocess.run(["/bin/sh", "-c", "%s > '%s' 2>&1 < /dev/null & echo $!; sleep 1" % (cmd, out_file)],
                       stdout=subprocess.PIPE, cwd=c.root, env=env_c(c), timeout=30)
    pid = int(r.stdout.decode().strip() or 0)
    try:
        d = wait_for(lambda: (read_json(st) or {}).get("pid") == pid and read_json(st), 20)
        time.sleep(3)
        alive = [p for p in processes() if p[0] == pid]
        kids = [p for p in processes() if p[1] == pid and "usage_check.py" in p[2]]
        ok("C2 serve started by sh, which exited after 1 s: 3 s later serve (pid %d, now a child of pid %s) and its "
           "counter still run, the file is by this serve" % (pid, alive[0][1] if alive else "?"),
           pid > 0 and d is not None and len(alive) == 1 and len(kids) == 1, (pid, d, alive, kids))
        if alive:
            os.kill(pid, signal.SIGTERM)
        gone = wait_for(lambda: not [p for p in processes() if p[0] == pid] and not left_behind(c.root), 10)
        ok("C2 then stopped by the test (SIGTERM): gone within 10 s, the status file removed, nothing left",
           gone and not os.path.exists(st), (left_behind(c.root), os.listdir(folder)))
    finally:
        for p in left_behind(c.root):
            try:
                os.kill(p[0], 9)
            except OSError:
                pass

    # serve killed with SIGKILL (it cannot clean up): what happens to its counter and to the file it leaves
    s = Serve(c, st, db="sigkill")
    try:
        d = s.wait_file(lambda x: x["line"].get("ok") is True, 30)
        kids = s.children()
        os.kill(s.p.pid, signal.SIGKILL)
        s.p.wait()
        t = time.time()
        gone = wait_for(lambda: not [p for p in processes() if kids and p[0] == kids[0][0]], 15)
        secs = time.time() - t
        info("serve killed with SIGKILL: its counter usage_check.py --watch (pid %s) %s (it looks at its parent "
             "after every look, --interval 0.5 here; the real default interval is 1.5 s)"
             % ([k[0] for k in kids], "exited by itself after %.1f s" % secs if gone else "was STILL RUNNING after 15 s"))
        ok("C2 SIGKILL of serve: its counter notices its parent is gone and exits by itself within 10 s (%.1f s)"
           % secs, d is not None and len(kids) == 1 and gone and secs <= 10, (d, kids))
        left = read_json(st)
        ok("C2 SIGKILL: the status file stays behind (by serve, pid of the dead serve %d)" % s.p.pid,
           left is not None and left["by"] == "serve" and left["pid"] == s.p.pid, left)
        starts = os.path.join(c.root, "starts_sigkill.txt")
        code, out, err, _ = progc(c, "genmon", st=st, db="sigkill", env=env_c(c, starts=starts))
        txt, tool, _, wrong = genmon_parts(out)
        time.sleep(1.5)
        ok("C2 genmon right after: the dead serve's file is under 30 s old, so its figure %r is shown and no count "
           "is started" % txt, code == 0 and not wrong and txt == title_by_hand(hand_figures(c)) and
           starts_in(starts) == ([], []), (code, out, err, starts_in(starts)))
        old = dict(left, written_at=time.time() - 40)
        write_status_by_hand(st, old["written_at"], "serve", old["pid"], old["line"])
        code, out, err, _ = progc(c, "genmon", st=st, db="sigkill", env=env_c(c, starts=starts))
        txt, tool, _, wrong = genmon_parts(out)
        d = wait_for(lambda: (read_json(st) or {}).get("by") == "count" and read_json(st), 20)
        ok("C2 the dead serve's file made 40 s old (no serve holds the .lock): genmon counts again (by 'count' after "
           "it) and says 'The background counter is not running', not 150 s of a stale figure",
           code == 0 and not wrong and d is not None and "The background counter is not running" in (tool or ""),
           (code, out, err, d))
    finally:
        s.cleanup()


def c3_genmon():
    print("\nC3 genmon: the panel text, the 30 second rule, one count at a time")
    c = Case("C", "c3")
    add_response(c, "msg_fixture_esc", model="a&b<c>", name="esc.jsonl")   # a model name with &, < and >
    h = hand_figures(c)
    want = title_by_hand(h)
    info("fixture plus a response of a model named 'a&b<c>' (no price): by hand %s, unpriced %s" % (want, h["unpriced"]))
    folder = os.path.join(c.root, "st1")
    os.makedirs(folder)
    st = os.path.join(folder, "status.json")
    starts = os.path.join(c.root, "starts1.txt")
    env = env_c(c, starts=starts)
    code, out, err, secs = progc(c, "genmon", st=st, env=env)
    txt, tool, click, wrong = genmon_parts(out)
    ok("C3 no status file: the first call prints '$-.--' and the tooltip starts with %r; exit 0 within 2 s (%.2f s)"
       % (COUNTING, secs), code == 0 and not wrong and txt == "$-.--" and (tool or "").startswith(COUNTING)
       and secs < 2, (code, out, err))
    t, last = time.time(), None
    while time.time() - t < 20:
        code, out, err, _ = progc(c, "genmon", st=st, env=env)
        last = (code, out, err)
        if genmon_parts(out)[0] == want:
            break
        time.sleep(0.5)
    d = read_json(st)
    counter, once = starts_in(starts)
    ok("C3 a later call prints %s (%.1f s after); the file is by 'count' (pid of a count-once process); exactly one "
       "count (usage_check.py --status started %d time(s), count-once %d)" % (want, time.time() - t, len(counter),
                                                                             len(once)),
       genmon_parts(last[1])[0] == want and d is not None and d["by"] == "count" and len(counter) == 1
       and d["pid"] in [r[0] for r in once], (last, d, counter, once))
    out = last[1]
    txt, tool, click, wrong = genmon_parts(out)
    ok("C3 escaping: the model a&b<c> reaches the tooltip as a&amp;b&lt;c&gt; (never raw); the markup is well formed "
       "(<txt>, <tool>, nothing else, every tag closed, every & an entity)", not wrong and "a&amp;b&lt;c&gt;" in out
       and "a&b<c>" not in out and any(l.endswith("a&b<c>: no price") for l in (tool or "").split("\n")),
       (wrong, out))
    first_count = read_json(st)
    if not ok("C3 a counted status file is there to go on with", isinstance(first_count, dict)
              and isinstance(first_count.get("line"), dict), first_count):
        return c, h, None
    # within 30 s of a count: no second count; genmon writes nothing; it returns fast
    before = folder_state(folder)
    raw = open(st, "rb").read()
    times = []
    for i in range(5):
        code, out, err, secs = progc(c, "genmon", st=st, env=env)
        times.append(secs)
        if genmon_parts(out)[0] != want or code != 0:
            break
    time.sleep(1)
    counter2, once2 = starts_in(starts)
    ok("C3 a fresh count file: 5 more calls print %s, start no count-once and no count (starts stay %d / %d), the "
       "file stays byte for byte; each call within 2 s (slowest %.2f s)" % (want, len(counter), len(once), max(times)),
       len(times) == 5 and code == 0 and genmon_parts(out)[0] == want and len(counter2) == 1 and once2 == once
       and open(st, "rb").read() == raw and max(times) < 2, (out, err, counter2, once2))
    ok("C3 genmon writes no file: the status folder is the same before and after (names, sizes, times): %s"
       % sorted(before), folder_state(folder) == before, (before, folder_state(folder)))
    # a count file older than 30 s: counted again, once
    good_line = read_json(st)["line"]
    old_line = dict(good_line, usd=0.01)
    write_status_by_hand(st, time.time() - 40, "count", 1, old_line)
    code, out, err, secs = progc(c, "genmon", st=st, env=env)
    txt, tool, _, wrong = genmon_parts(out)
    first = (tool or "").split("\n")[0]
    d = wait_for(lambda: (read_json(st) or {}).get("pid") != 1 and read_json(st), 20)
    for i in range(3):
        progc(c, "genmon", st=st, env=env)
    time.sleep(1)
    counter3, once3 = starts_in(starts)
    ok("C3 a count file 40 s old (usd 0.01): genmon shows its figure $0.01+ with %r, then it is counted again exactly "
       "once (counter starts %d -> %d after 3 more calls), usd back to the real figure" % (first, len(counter2),
                                                                                         len(counter3)),
       code == 0 and not wrong and txt == "$0.01+" and first.startswith("Figure from ") and first.endswith(
           "; counting again") and d is not None and near(d["line"]["usd"], h["usd"], 1e-6) and len(counter3) == 2,
       (out, d, counter3))
    write_status_by_hand(st, time.time() - 25, "count", 1, old_line)
    code, out, err, secs = progc(c, "genmon", st=st, env=env)
    time.sleep(1.5)
    counter4, _ = starts_in(starts)
    ok("C3 a count file 25 s old: shown as it is ($0.01+), no count started (counter starts stay %d)" % len(counter3),
       code == 0 and genmon_parts(out)[0] == "$0.01+" and len(counter4) == len(counter3)
       and read_json(st)["pid"] == 1, (out, counter4))

    # count-once itself: the 30 second rule and the count lock
    import fcntl
    starts_once = os.path.join(c.root, "starts_once.txt")
    env_once = env_c(c, starts=starts_once)
    write_status_by_hand(st, time.time() - 5, "count", 1, good_line)
    raw = open(st, "rb").read()
    code, out, err, secs = progc(c, "count-once", st=st, env=env_once)
    ok("C3 count-once run directly on a count file 5 s old: exit 0, no count (%s), the file unchanged"
       % (starts_in(starts_once)[0] or "no usage_check.py start"), code == 0 and not starts_in(starts_once)[0]
       and open(st, "rb").read() == raw, (code, err, starts_in(starts_once)))
    lock_dir = os.path.join(c.root, "st_lock")
    os.makedirs(lock_dir)
    st_lock = os.path.join(lock_dir, "status.json")
    for held in (".count.lock", ".lock"):
        fd = os.open(st_lock + held, os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            code, out, err, secs = progc(c, "count-once", st=st_lock, env=env_once, db="lock")
        finally:
            os.close(fd)
        ok("C3 count-once with no status file while this test holds %s (%s): exit 0 within %.1f s, no count, no "
           "status file" % (os.path.basename(st_lock) + held, "another count runs" if held == ".count.lock" else
                            "a serve runs", secs), code == 0 and not starts_in(starts_once)[0]
           and not os.path.exists(st_lock), (code, err, starts_in(starts_once)))

    # 8 calls at the same moment, no status file: exactly one count
    folder8 = os.path.join(c.root, "st8")
    os.makedirs(folder8)
    st8 = os.path.join(folder8, "status.json")
    starts8 = os.path.join(c.root, "starts8.txt")
    env8 = env_c(c, starts=starts8)
    cmd = [PY, "-B", PROG_C, "genmon"] + paths(c, "eight") + ["--status-file", st8]
    ps = [subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                           cwd=c.root, env=env8) for i in range(8)]
    results = [(p.wait(30), p.stdout.read().decode("utf-8", "replace")) for p in ps]
    for p in ps:
        p.stdout.close()
        p.stderr.close()
    d = wait_for(lambda: (read_json(st8) or {}).get("by") == "count" and read_json(st8), 20)
    wait_for(lambda: not count_onces(folder8), 15)
    time.sleep(1)
    counter8, once8 = starts_in(starts8)
    ok("C3 8 genmon calls started at the same moment, no status file: all exit 0 with '$-.--'; %d count-once "
       "processes were started, exactly one count ran (usage_check.py --status started %d time(s), noted by a "
       "sitecustomize.py hook that records every Python start); the file is by that count-once (pid %s)"
       % (len(once8), len(counter8), d and d["pid"]),
       all(r[0] == 0 and genmon_parts(r[1])[0] == "$-.--" for r in results) and len(counter8) == 1
       and d is not None and d["pid"] == counter8[0][1] and near(d["line"]["usd"], h["usd"], 1e-6),
       (results, counter8, once8, d))

    # the click command: only with xfce4-terminal on PATH and without --no-click; never started
    folder_c = os.path.join(c.root, "st_click")
    os.makedirs(folder_c)
    st_c = os.path.join(folder_c, "status.json")
    write_status_by_hand(st_c, time.time(), "count", 1, good_line)
    marker = os.path.join(C_DIR, "terminal_started.txt")
    exe = executable_of(PY)
    code, out, err, _ = progc(c, "genmon", st=st_c, env=env_c(c, PATH=FAKEBIN + os.pathsep + SYSTEMD_PATH))
    txt, tool, click, wrong = genmon_parts(out)
    want_click = ["xfce4-terminal", "--hold", "--title=claude-meter", "-x", exe, PROG_C, "status", "--db", c.db(),
                  "--root", c.projects, "--hermes-db", c.state_db, "--prices", c.prices, "--model-names", c.names,
                  "--settings", c.settings]
    words = shlex_split(click) if click else None
    ok("C3 a made-up xfce4-terminal first on PATH: one <txtclick> line; split like a shell it is %s ...; the "
       "made-up terminal was not started" % want_click[:7], code == 0 and not wrong and words == want_click
       and not os.path.exists(marker), (out, words, os.path.exists(marker)))
    code, out, err, _ = progc(c, "genmon", "--no-click", st=st_c,
                              env=env_c(c, PATH=FAKEBIN + os.pathsep + SYSTEMD_PATH))
    ok("C3 the same with --no-click: no <txtclick>", code == 0 and genmon_parts(out)[3] == [] and
       "<txtclick>" not in out and genmon_parts(out)[0] == want, out)
    if shutil.which("xfce4-terminal", path=SYSTEMD_PATH):
        skip("C3 no xfce4-terminal on PATH: no <txtclick>", "an xfce4-terminal exists in %s" % SYSTEMD_PATH)
    else:
        code, out, err, _ = progc(c, "genmon", st=st_c, env=env_c(c, PATH=SYSTEMD_PATH))
        ok("C3 PATH %s (no xfce4-terminal): no <txtclick>" % SYSTEMD_PATH, code == 0 and "<txtclick>" not in out
           and genmon_parts(out)[0] == want and not genmon_parts(out)[3], out)

    # broken status files: read as no file; a count replaces them
    broken = {"half": '{"written_at": %f, "by": "co' % time.time(), "empty": "", "list": "[1, 2, 3]",
              "future": json.dumps({"written_at": time.time() + 3600, "by": "count", "pid": 1, "line": good_line})}
    results = {}
    for name, content in sorted(broken.items()):
        f_dir = os.path.join(c.root, "st_" + name)
        os.makedirs(f_dir)
        with open(os.path.join(f_dir, "status.json"), "w", encoding="utf-8") as f:
            f.write(content)
        code, out, err, secs = progc(c, "genmon", st=os.path.join(f_dir, "status.json"), db="b_" + name)
        txt, tool, _, wrong = genmon_parts(out)
        results[name] = (code, txt, (tool or "").split("\n")[0], wrong, "Traceback" in out + err, secs)
    ok("C3 a status file that is half a JSON object, empty, a JSON list, or has a written_at an hour ahead: exit 0, "
       "no traceback, well formed, '$-.--' and %r (read as no file)" % COUNTING,
       all(r[0] == 0 and r[1] == "$-.--" and r[2] == COUNTING and not r[3] and not r[4] for r in results.values()),
       results)
    def obj(n):
        d = read_json(os.path.join(c.root, "st_" + n, "status.json"))
        return d if isinstance(d, dict) else {}
    fixed = wait_for(lambda: all(obj(n).get("by") == "count" for n in broken), 25)
    got = {n: (obj(n).get("line") or {}).get("usd") for n in broken}
    ok("C3 each broken file was replaced by a count (by 'count', usd = the sum by hand): %s" % got,
       fixed and all(near(v, h["usd"], 1e-6) for v in got.values()), got)

    missing = os.path.join(c.root, "no_such_folder", "status.json")
    code, out, err, secs = progc(c, "genmon", st=missing)
    txt, tool, _, wrong = genmon_parts(out)
    code2, out2, err2, _ = progc(c, "count-once", st=missing)
    ok("C3 the status file's folder does not exist: genmon exit 0, no traceback, the tooltip says 'Cannot count: the "
       "folder of the status file cannot be written'; count-once exit 0; the folder is still not there",
       code == 0 and not wrong and txt == "$-.--" and "Cannot count: the folder of the status file cannot be written"
       in (tool or "") and "Traceback" not in out + err + out2 + err2 and code2 == 0
       and not os.path.exists(os.path.dirname(missing)), (code, out, err, code2, err2))
    ro = os.path.join(c.root, "read_only")
    os.makedirs(ro)
    os.chmod(ro, 0o555)
    try:
        if os.access(ro, os.W_OK):
            skip("C3 a folder that cannot be written", "this user can write a 0555 folder (root?)")
        else:
            st_ro = os.path.join(ro, "status.json")
            code, out, err, secs = progc(c, "genmon", st=st_ro)
            txt, tool, _, wrong = genmon_parts(out)
            code2, out2, err2, _ = progc(c, "count-once", st=st_ro)
            ok("C3 the status file's folder cannot be written (mode 0555): genmon exit 0, the 'Cannot count' line, no "
               "traceback; count-once exit 0; the folder stays empty", code == 0 and not wrong and "Cannot count: "
               "the folder of the status file cannot be written" in (tool or "") and "Traceback" not in
               out + err + out2 + err2 and code2 == 0 and os.listdir(ro) == [], (code, out, err, code2, err2))
    finally:
        os.chmod(ro, 0o755)

    noplug = os.path.join(C_DIR, "code_noplugin")      # a code copy without plugin/claude-meter.py
    os.makedirs(os.path.join(noplug, "linux"))
    shutil.copy2(os.path.join(CODE_C, "usage_check.py"), noplug)
    shutil.copy2(PROG_C, os.path.join(noplug, PROG_REL))
    np_dir = os.path.join(c.root, "st_noplugin")
    os.makedirs(np_dir)
    st_np = os.path.join(np_dir, "status.json")
    prog_np = os.path.join(noplug, PROG_REL)
    code, out, err, _ = progc(c, "genmon", st=st_np, prog=prog_np)
    txt, tool, _, wrong = genmon_parts(out)
    code2, out2, err2, _ = progc(c, "count-once", st=st_np, prog=prog_np)
    d = read_json(st_np)
    ok("C3 a code copy without plugin/claude-meter.py: genmon exit 0, '\u26a0 claude-meter', the tooltip names the "
       "missing file, no traceback; count-once exit 0 and writes a line ok false saying so",
       code == 0 and not wrong and txt == "\u26a0 claude-meter" and "claude-meter.py is missing" in (tool or "")
       and "Traceback" not in out + err + out2 + err2 and code2 == 0 and d is not None and d["line"]["ok"] is False
       and "is missing" in d["line"]["error"], (code, out, err, code2, err2, d))
    wait_for(lambda: not count_onces(c.root), 15)
    return c, h, good_line


def shlex_split(s):
    import shlex
    return shlex.split(s)


def c4_unit():
    print("\nC4 print-unit: the systemd user unit")
    c = Case("C", "c4")
    folder = os.path.join(c.root, "status")
    os.makedirs(folder)
    st = os.path.join(folder, "status.json")
    exe = executable_of(PY)
    code, out, err, _ = progc(c, "print-unit", "--interval", "0.5", st=st)
    lines = out.split("\n")
    execs = [l for l in lines if l.startswith("ExecStart=")]
    words = [w.replace("%%", "%") for w in shlex_split(execs[0][len("ExecStart="):])] if len(execs) == 1 else []
    want = [exe, PROG_C, "serve", "--db", c.db(), "--root", c.projects, "--hermes-db", c.state_db,
            "--prices", c.prices, "--model-names", c.names, "--settings", c.settings, "--status-file", st,
            "--interval", "0.5"]
    ok("C4 print-unit: exit 0; [Unit], [Service], [Install]; one ExecStart, which split like a shell is exactly "
       "[python, program, 'serve', the options]", code == 0 and words == want and all(
           x in lines for x in ("[Unit]", "[Service]", "[Install]")), (code, out, err, words))
    exist = [words[0], words[1]] + [words[i + 1] for i, w in enumerate(words) if w in ("--root", "--hermes-db",
                                                                                  "--prices", "--model-names",
                                                                                  "--settings")]
    made = [words[i + 1] for i, w in enumerate(words) if w in ("--db", "--status-file")]
    ok("C4 every path is absolute; python, program, root, hermes-db, prices, model-names, settings exist; the "
       "folders of --db and --status-file exist (those files are made by the counter)",
       words and all(os.path.isabs(p) for p in exist + made) and all(os.path.exists(p) for p in exist)
       and all(os.path.isdir(os.path.dirname(p)) for p in made), (exist, made))

    # the unit's command, run with the environment of a systemd user service
    senv = {"HOME": c.home, "PATH": SYSTEMD_PATH, "USER": os.environ.get("USER", "u"),
            "LOGNAME": os.environ.get("USER", "u"), "TMPDIR": os.path.join(c.root, "tmp"),
            "PYTHONDONTWRITEBYTECODE": "1"}
    os.makedirs(senv["TMPDIR"], exist_ok=True)
    h = hand_figures(c)
    s = Serve(c, st, cmd=words, env=senv)
    try:
        d = s.wait_file(lambda x: x["line"].get("ok") is True, 30)
        code, out, err, _ = progc(c, "genmon", st=st, env=senv)
        txt, tool, click, wrong = genmon_parts(out)
        ok("C4 the ExecStart words run with a systemd user service's environment (PATH %s, no LANG, no LC_*, only "
           "HOME USER LOGNAME; TMPDIR and PYTHONDONTWRITEBYTECODE added by the test): serve writes usd %r = by hand "
           "%.6f; genmon in the same environment prints %s, no click" % (SYSTEMD_PATH, d and d["line"]["usd"],
                                                                         h["usd"], txt),
           d is not None and near(d["line"]["usd"], h["usd"], 1e-6) and code == 0 and not wrong
           and txt == title_by_hand(h) and click is None, (d, out, err, open(s.err.name, "rb").read()[-300:]))
        code, secs = s.stop()
        ok("C4 then SIGTERM: exit 0, the status file removed, nothing left",
           code == 0 and not os.path.exists(st) and not wait_for(lambda: left_behind(c.root), 1),
           (code, left_behind(c.root)))
    finally:
        s.cleanup()

    odd = os.path.join(c.root, "a folder 100% odd")
    os.makedirs(odd)
    odd_settings = os.path.join(odd, "settings.json")
    shutil.copy2(c.settings, odd_settings)
    code, out, err, _ = progc(c, "print-unit", "--settings", odd_settings, st=st, given=False)
    execs = [l for l in out.split("\n") if l.startswith("ExecStart=")]
    value = execs[0][len("ExecStart="):] if execs else ""
    import re
    words = [w.replace("%%", "%") for w in shlex_split(value)] if value else []
    i = words.index("--settings") if "--settings" in words else -1
    ok("C4 a path with a space and a %%: written in double quotes with %% doubled (%s); split and undoubled it is the "
       "path; no single %% anywhere in ExecStart" % ('"%s"' % odd_settings.replace("%", "%%")),
       code == 0 and i >= 0 and words[i + 1] == odd_settings and '"%s"' % odd_settings.replace("%", "%%") in value
       and "%" not in re.sub("%%", "", value), (code, value, err))
    refused = {}
    for ch, name in (('"', "double quote"), ("'", "single quote"), ("\\", "backslash"), ("$", "dollar sign"),
                     ("\n", "line break")):
        code, out, err, _ = progc(c, "print-unit", "--settings", os.path.join(c.root, "bad%sname" % ch,
                                                                            "settings.json"), st=st, given=False)
        refused[name] = (code, out, "cannot write this path safely" in err)
    ok("C4 a path with a double quote, single quote, backslash, dollar sign or line break: exit 1, nothing on "
       "standard output, the reason on standard error", all(r[0] == 1 and r[1] == "" and r[2]
                                                             for r in refused.values()), refused)
    r = subprocess.run([PY, "-B", PROG_C, "print-unit"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       cwd=c.root, env=env_c(c), timeout=60)
    execs = [l for l in r.stdout.decode().split("\n") if l.startswith("ExecStart=")]
    ok("C4 print-unit with no option (run on the code copy, so its defaults are inside test_tmp/linux/C/code; it "
       "starts nothing): ExecStart is exactly [python, program, 'serve'], serve then uses its defaults",
       r.returncode == 0 and len(execs) == 1 and shlex_split(execs[0][len("ExecStart="):]) == [exe, PROG_C, "serve"],
       (r.returncode, execs, r.stderr))


def c5_pythons(c, h):
    print("\nC5 serve and genmon under every Python found")
    pys = other_pythons()
    info("Pythons found: " + "; ".join("%s (%s)" % p for p in pys))
    want = title_by_hand(h)
    for i, (p, ver) in enumerate(pys):
        folder = os.path.join(c.root, "py%d" % i)
        os.makedirs(folder)
        st = os.path.join(folder, "status.json")
        s = Serve(c, st, py=p, db="py%d_serve" % i)
        try:
            d = s.wait_file(lambda x: x["line"].get("ok") is True, 30)
            code, secs = s.stop()
        finally:
            s.cleanup()
        starts = os.path.join(c.root, "starts_py%d.txt" % i)
        env = env_c(c, starts=starts)
        code1, out1, err1, _ = progc(c, "genmon", py=p, st=st, env=env, db="py%d" % i)
        last = wait_for(lambda: genmon_parts(progc(c, "genmon", py=p, st=st, env=env, db="py%d" % i)[1])[0] == want,
                        20, step=0.5)
        d2 = read_json(st)
        counter, once = starts_in(starts)
        exe = executable_of(p)
        ok("C5 %s (Python %s): serve's usd %r and the count's usd %r equal the sum by hand %.6f; serve exit 0 on "
           "SIGTERM; genmon '$-.--' then %s; count-once ran under this Python (%s)" % (
               p, ver, d and d["line"]["usd"], d2 and d2["line"]["usd"], h["usd"], want, exe),
           d is not None and near(d["line"]["usd"], h["usd"], 1e-6) and code == 0 and genmon_parts(out1)[0] == "$-.--"
           and last and d2 is not None and d2["by"] == "count" and near(d2["line"]["usd"], h["usd"], 1e-6)
           and len(counter) == 1 and once and all(r[2] == exe for r in once + counter), (d, code, out1, err1, d2,
                                                                                        counter, once))


def part_c():
    if not DUCKDB:
        ok("C the duckdb program was found (search order of usage_check.py)", False, "not found")
        return
    before = outside_snapshot()
    program, marker = c_setup()
    if program != os.path.join(REPO, PROG_REL):
        info("%s is set: testing %s instead of %s" % (PROGRAM_ENV, program, PROG_REL))
    files = tree_paths(CODE_C)
    c1_static(program)
    try:
        c2_serve()
        c, h, _ = c3_genmon()
        c4_unit()
        c5_pythons(c, h)
    finally:
        wait_for(lambda: not count_onces(C_DIR), 15)
        for p in left_behind(C_DIR):
            try:
                os.kill(p[0], 9)
            except OSError:
                pass
    ok("C the code copy holds only what was copied (plugin/ only claude-meter.py, no __pycache__, no status file)",
       tree_paths(CODE_C) == files, sorted(tree_paths(CODE_C) ^ files))
    ok("C the made-up xfce4-terminal was never started", not os.path.exists(marker))
    left = left_behind(C_DIR)
    ok("C no process of part C is left", not left, left)
    ok("C the project folder holds no status.json (nor .lock, .count.lock, .tmp)",
       not [n for n in os.listdir(REPO) if n.startswith("status.json")], os.listdir(REPO))
    ok("C the project's plugin/ holds only claude-meter.py", sorted(os.listdir(os.path.join(REPO, "plugin")))
       == ["claude-meter.py"], os.listdir(os.path.join(REPO, "plugin")))
    check_outside("C nothing was created outside test_tmp/linux by part C", before)


# ---------------------------------------------------------------- part D: the installer check on Linux

D_DIR = os.path.join(TMP, "D")
INSTALLER_REL = os.path.join("linux", "install_linux.sh")
# another installer file to test in part D instead of linux/install_linux.sh (a broken copy, to show that the
# checks can fail); the default is the real file
INSTALLER_ENV = "CLAUDE_METER_TEST_INSTALLER"
OLD_INSTALL = os.path.join(REPO, "backups", "linux_before", "install.sh")   # install.sh before task D1
# made-up programs: each notes its name and arguments in the case's calls file
FAKE_NAMES = ("uname", "dpkg-query", "systemctl", "loginctl", "xfce4-panel", "xfce4-terminal", "apt", "apt-get",
              "sudo", "curl", "wget", "defaults", "sw_vers", "xcode-select")
NEVER = ("apt", "apt-get", "sudo", "curl", "wget", "systemctl", "loginctl", "defaults", "xfce4-terminal",
         "sw_vers", "xcode-select")                 # never started by the Linux installer
# the basic programs the installer and the made-up scripts need, linked one by one into a folder of their own
BASIC = ("bash", "sh", "env", "cat", "cp", "sed", "head", "tail", "tr", "wc", "dirname", "basename", "grep", "mkdir")
FORBIDDEN = ("sudo", "apt", "apt-get", "curl", "wget", "systemctl", "loginctl")
MAC_ONLY = ("sw_vers", "xcode-select", "defaults", "osascript", "/Applications")
PRINTERS = {"say": "printf '%s\\n' \"$*\";", "cmd": "printf '    %s\\n' \"$*\";",
            "bad": "printf 'PROBLEM: %s\\n' \"$*\"; PROBLEMS=$((PROBLEMS + 1));"}
INDENT = "    "
CURL_LINE = "curl https://install.duckdb.org | bash"
GENMON_APT = "sudo apt install xfce4-genmon-plugin"
PRETTY = "Ubuntu 24.04.9 LTS (made up for the test)"
WEEK_LINE = "This week so far (since Friday 06:00) at API prices: "
FIVE = ["mkdir -p ~/.config/systemd/user", None, "systemctl --user daemon-reload",
        "systemctl --user enable --now claude-meter.service", "loginctl enable-linger"]   # None: the print-unit line
PANEL_STEPS = ["Right-click the panel, Panel, Add New Items, choose Generic Monitor, Add.",
               "Right-click the new item, Properties; put this into the Command field:",
               "Switch the Label off; set the Period to 5 seconds."]


def sh_parts(line):
    """One line of shell -> (the text outside quotes, [single-quoted texts], [double-quoted texts]); a comment ends
    the line. None when a quote is not closed on the line (then the line is read as code by the caller)."""
    code, sq, dq = [], [], []
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        if ch == "\\":
            code.append(line[i:i + 2])
            i += 2
        elif ch == "'":
            j = line.find("'", i + 1)
            if j < 0:
                return None
            sq.append(line[i + 1:j])
            code.append(" ")
            i = j + 1
        elif ch == '"':
            j, buf = i + 1, []
            while j < n and line[j] != '"':
                buf.append(line[j:j + 2] if line[j] == "\\" else line[j])
                j += 2 if line[j] == "\\" else 1
            if j >= n:
                return None
            dq.append("".join(buf))
            code.append(" ")
            i = j + 1
        elif ch == "#" and (i == 0 or line[i - 1] in " \t;"):
            break
        else:
            code.append(ch)
            i += 1
    return "".join(code), sq, dq


def d1_scan(text):
    """-> list of (line number, what is wrong) in an installer file. The rules (see d1_static)."""
    import re
    word = re.compile(r"(?<![\w-])(%s)(?![\w-])" % "|".join(re.escape(w) for w in sorted(FORBIDDEN, key=len,
                                                                                         reverse=True)))
    lookup = re.compile(r"command -v (%s)(?![\w-])" % "|".join(re.escape(w) for w in FORBIDDEN))
    bad = []
    defs = {}
    for no, line in enumerate(text.split("\n"), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = re.match(r"^(\w+)\(\) \{ (.*) \}$", s)
        if m and m.group(1) in PRINTERS:
            defs.setdefault(m.group(1), []).append(m.group(2))
        for w in MAC_ONLY:
            if w in line:
                bad.append((no, "macOS-only word %r" % w))
        parts = sh_parts(line)
        code, sq, dq = parts if parts is not None else (line, [], [])
        if re.search(r"\b(eval|exec|source|alias)\b|`|\b(bash|sh) -c\b|subprocess|popen|os\.system", line):
            bad.append((no, "eval, exec, source, alias, a backtick, bash -c / sh -c or a way of starting a program "
                            "from Python"))
        if re.search(r"(^|[;&|{(]\s*)\.\s", code):
            bad.append((no, "'. file' (runs another file)"))
        first = code.split()[0] if code.split() else ""
        printer = first in PRINTERS and parts is not None
        outside = lookup.sub(" ", code + " " + " ".join(dq))      # code and double-quoted text: may run things
        for w in word.findall(outside):
            bad.append((no, "%r outside single-quoted printed text (only 'command -v %s' may look it up)" % (w, w)))
        if not printer:
            for w in set(word.findall(" ".join(sq))):
                bad.append((no, "%r inside single quotes on a line that is not a say/cmd/bad line" % w))
        # where a redirection can act: the code, and double-quoted text (it may hold $(...)); on a say/cmd/bad
        # line double-quoted text without $( is only printed
        runs = code + " " + " ".join(d for d in dq if not printer or "$(" in d)
        for m in re.finditer(r">>?\s*(\S*)", runs):
            if not m.group(1).startswith(("/dev/null", "&1", "&2")):
                bad.append((no, "a redirection to %r (only /dev/null, &1, &2 are allowed)" % m.group(1)))
    for name, body in PRINTERS.items():
        if defs.get(name) != [body]:
            bad.append((0, "%s() is not defined exactly once as { %s }: %r" % (name, body, defs.get(name))))
    return bad


def d1_static(installer):
    print("\nD1 bash -n and a static scan of install.sh and linux/install_linux.sh")
    for path in (os.path.join(REPO, "install.sh"), installer):
        r = subprocess.run(["/bin/bash", "-n", path], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV,
                           timeout=30)
        ok("D1 bash -n %s: exit 0, nothing said" % os.path.relpath(path, REPO), r.returncode == 0 and not r.stderr,
           (r.returncode, r.stderr))
    text = script_text(installer)
    ok("D1 linux/install_linux.sh starts with #!/bin/bash and set -u comes before the first command",
       text.startswith("#!/bin/bash\n") and "\nset -u\n" in text
       and text.index("\nset -u\n") < min(text.index(x) for x in ("\nHERE=", "\nsay()") if x in text), text[:60])
    bad = d1_scan(text)
    info("how: every line that is not a comment is split into the text outside quotes, the single-quoted texts and "
         "the double-quoted texts. The words %s may stand only inside single quotes (where the shell runs and "
         "expands nothing) on a line whose first word is say, cmd or bad, and those three must be defined once, "
         "each only a printf of its arguments; outside single quotes only 'command -v WORD' (a lookup that starts "
         "nothing) is allowed. No eval, exec, source, alias, backtick, bash -c, sh -c, '. file'; every redirection "
         "goes to /dev/null, &1 or &2. A line with an open quote is read as code." % ", ".join(FORBIDDEN))
    ok("D1 static scan: sudo, apt, apt-get, curl, wget, systemctl, loginctl only in printed text; no macOS-only "
       "word (%s); no other way of running a command; writes only to /dev/null" % ", ".join(MAC_ONLY), not bad, bad)
    # the scan itself can fail: lines that break each rule
    samples = ["curl https://install.duckdb.org | bash", "say \"$(curl -s x)\"", "x='sudo apt install a'",
               "cmd 'a' ; sudo true", "eval \"$X\"", "say hi > out.txt", "say 'run defaults write x'",
               "systemctl --user daemon-reload", "if wget -q x; then :; fi"]
    caught = [s for s in samples if d1_scan(text + "\n" + s + "\n")]
    ok("D1 the scan catches each of %d made-up bad lines added to the file" % len(samples), caught == samples,
       sorted(set(samples) - set(caught)))
    old = script_text(os.path.join(REPO, "install.sh"))
    sys_line = [l for l in old.split("\n") if "exec bash" in l]
    ok("D1 install.sh hands over with exec bash \"$HERE/linux/install_linux.sh\" \"$@\" before its first macOS line "
       "(sw_vers)", len(sys_line) == 1 and sys_line[0].strip() == 'exec bash "$HERE/linux/install_linux.sh" "$@"'
       and old.index("exec bash") < old.index("sw_vers"), sys_line)


def basic_bin():
    """A folder of links to the basic programs only (no python3, duckdb, curl or any program the tests fake)."""
    folder = os.path.join(D_DIR, "basic")
    os.makedirs(folder)
    for n in BASIC:
        p = shutil.which(n, path="/bin:/usr/bin")
        if p:
            os.symlink(p, os.path.join(folder, n))
    return folder


def python_bin(name="pybin", version=None, calls=None):
    """A folder with only python3: a link to this Python, or (version) a made-up python3 that says that version."""
    folder = os.path.join(D_DIR, name)
    os.makedirs(folder)
    p = os.path.join(folder, "python3")
    if version is None:
        os.symlink(os.path.realpath(PY), p)
    else:
        with open(p, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nprintf '%%s\\n' \"python3 $*\" >> '%s'\necho 'Python %s'\n" % (calls, version))
        os.chmod(p, 0o755)
    return folder


def fake_bin(folder, uname="Linux", dpkg="installed", omit=()):
    """The made-up programs in folder (each notes 'name args' in folder/calls.txt). -> (folder, calls file)."""
    os.makedirs(folder)
    calls = os.path.join(folder, "calls.txt")
    act = {"uname": "echo %s" % uname, "xfce4-panel": "exit 0",
           "dpkg-query": "printf 'install ok installed'" if dpkg == "installed" else "exit 1"}
    for n in FAKE_NAMES:
        if n in omit or (n == "uname" and uname is None):
            continue
        p = os.path.join(folder, n)
        with open(p, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nprintf '%%s\\n' \"%s $*\" >> '%s'\n%s\n" % (n, calls, act.get(n, "exit 0")))
        os.chmod(p, 0o755)
    return folder, calls


def calls_of(calls):
    try:
        with open(calls, encoding="utf-8") as f:
            return [l for l in f.read().split("\n") if l]
    except OSError:
        return []


def copy_project(dest, installer):
    """What install.sh needs, copied to dest: install.sh, usage_check.py, settings.example.json, plugin/, linux/
    (with the installer under test), prices.csv and model_names.csv of the fixture. No settings.json."""
    os.makedirs(dest)
    for n in ("install.sh", "usage_check.py", "settings.example.json"):
        shutil.copy2(os.path.join(REPO, n), dest)
    for n in ("prices.csv", "model_names.csv"):
        shutil.copy2(os.path.join(FIX, n), dest)
    for d in ("plugin", "linux"):
        shutil.copytree(os.path.join(REPO, d), os.path.join(dest, d), ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(installer, os.path.join(dest, INSTALLER_REL))
    return dest


def put_duckdb(c, where=".local/bin"):
    """A duckdb in the made-up home: a link to the real program at ~/<where>/duckdb, or (where='cli') the layout
    of DuckDB's install script: ~/.duckdb/cli/<version>/duckdb and ~/.duckdb/cli/latest -> <version>."""
    real = os.path.realpath(DUCKDB)
    if where == "cli":
        cli = os.path.join(c.home, ".duckdb", "cli")
        os.makedirs(os.path.join(cli, "9.9.9"))
        os.symlink(real, os.path.join(cli, "9.9.9", "duckdb"))
        os.symlink(os.path.join(cli, "9.9.9"), os.path.join(cli, "latest"))
        return os.path.join(cli, "latest", "duckdb")
    os.makedirs(os.path.join(c.home, where))
    os.symlink(real, os.path.join(c.home, where, "duckdb"))
    return os.path.join(c.home, where, "duckdb")


APPLE_PYC = os.path.join("Library", "Caches", "com.apple.python")


def apple_cache(p):
    """True for the byte-code cache macOS's /usr/bin/python3 keeps under ~/Library/Caches/com.apple.python (and the
    two folders above it); only on macOS."""
    return sys.platform == "darwin" and (p in ("Library", os.path.join("Library", "Caches"))
                                         or p == APPLE_PYC or p.startswith(APPLE_PYC + os.sep))


class DRun:
    """One case of part D: a made-up home (Case), a project copy, made-up programs; run() runs an installer file
    of the copy with standard input from /dev/null and records the made-up home before and after."""
    apple_said = False

    def __init__(self, name, installer, claude=True, hermes=True, duckdb=".local/bin", uname="Linux",
                 dpkg="installed", omit=(), py="link", folder="proj", os_release=True, part="D"):
        self.c = Case(part, name, claude=claude, hermes=hermes, duckdb_path="")
        self.duckdb = put_duckdb(self.c, duckdb) if duckdb else None
        self.proj = copy_project(os.path.join(self.c.root, folder), installer)
        self.fake, self.calls = fake_bin(os.path.join(self.c.root, "fake"), uname=uname, dpkg=dpkg, omit=omit)
        dirs = [self.fake, D_BASIC]
        if py == "link":
            dirs.append(D_PYBIN)
            self.py = os.path.join(D_PYBIN, "python3")
        elif py == "old":
            dirs.append(python_bin("pyold_" + name, "3.7.9", self.calls))
            self.py = None
        else:
            self.py = None
        self.path = os.pathsep.join(dirs)
        self.os_release = os.path.join(self.c.root, "os-release")
        if os_release:
            with open(self.os_release, "w", encoding="utf-8") as f:
                f.write('NAME="Ubuntu"\nPRETTY_NAME="%s"\nID=ubuntu\n' % PRETTY)
        self.tmp = os.path.join(self.c.root, "tmp")
        os.makedirs(self.tmp)
        self.home_new = []                       # what a run added to or took from the made-up home

    def env(self, **extra):
        e = {k: v for k, v in os.environ.items()
             if k != "AI_AGENT" and not k.startswith("PYTHON") and not k.startswith("CLAUDE_METER_")}
        e.update(HOME=self.c.home, PATH=self.path, TMPDIR=self.tmp, CLAUDE_METER_OS_RELEASE=self.os_release)
        for k, v in extra.items():
            if v is None:
                e.pop(k, None)
            else:
                e[k] = v
        return e

    def run(self, script=INSTALLER_REL, env=None):
        """-> (exit code, stdout, stderr)."""
        before = tree_paths(self.c.home)
        r = subprocess.run(["/bin/bash", os.path.join(self.proj, script)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self.proj,
                           env=env if env is not None else self.env(), timeout=180)
        changed = tree_paths(self.c.home) ^ before
        apple = sorted(p for p in changed if apple_cache(p))
        if apple and not DRun.apple_said:
            DRun.apple_said = True
            info("left out of the made-up home comparison: %s (%d paths): macOS's own /usr/bin/python3 writes the "
                 "byte code of its standard library there in whatever HOME it gets; it does not exist on Linux"
                 % (APPLE_PYC, len(apple)))
        self.home_new += sorted(p for p in changed if not apple_cache(p))
        return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def copy_lines(out):
    """The lines for the owner to copy: printed alone with the indent of four spaces."""
    return [l[len(INDENT):] for l in out.split("\n") if l.startswith(INDENT) and not l.startswith(INDENT + " ")]


def never_started(run, also=()):
    """-> what the calls file shows of the programs that must never start, and dpkg-query calls without -W."""
    out = []
    for l in calls_of(run.calls):
        name = l.split(" ", 1)[0]
        if name in NEVER + tuple(also) or (name == "dpkg-query" and not l.startswith("dpkg-query -W ")):
            out.append(l)
    return out


def d_common(label, run, code, out, err):
    """Checks every Linux run must pass: no forbidden program started, no file mode changed, the made-up home
    unchanged, nothing on standard error, the first line."""
    ok("%s: none of %s was started; dpkg-query only with -W (calls file: %s)" % (
        label, ", ".join(NEVER), "; ".join(calls_of(run.calls)) or "empty"), not never_started(run),
       never_started(run))
    ok("%s: the made-up home is unchanged (no ~/.config, no ~/.local change); nothing on standard error" % label,
       not run.home_new and err == "", (run.home_new, err))


def week_figure(out):
    w = [l[len(WEEK_LINE):] for l in out.split("\n") if l.startswith(WEEK_LINE)]
    return w[0] if len(w) == 1 else None


def five_lines(P):
    return [P + " print-unit > ~/.config/systemd/user/claude-meter.service" if x is None else x for x in FIVE]


def d2_everything(installer):
    print("\nD2 everything present (made-up uname Linux, duckdb in the made-up home, dpkg-query answers 'install ok "
          "installed', xfce4-panel, systemctl, curl)")
    import shlex
    r = DRun("d2", installer)
    code, out, err = r.run()
    info("full output of this run:")
    for l in out.split("\n"):
        info("| " + l)
    d_common("D2", r, code, out, err)
    h = hand_figures(r.c)
    env = r.env()
    s = subprocess.run([r.py, os.path.join(r.proj, PROG_REL), "status", "--short"], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, cwd=r.proj, env=env, timeout=120)
    short = s.stdout.decode("utf-8", "replace").strip()
    fig = week_figure(out)
    ok("D2 exit 0, no PROBLEM line; the first line is the PRETTY_NAME of the os-release file; the week figure %r "
       "equals status --short on the same home (%r) and the sum by hand (%s)" % (fig, short, title_by_hand(h)),
       code == 0 and "PROBLEM" not in out and out.split("\n")[0] == PRETTY and fig == short == title_by_hand(h)
       and s.returncode == 0, (code, out, short))
    with open(os.path.join(r.proj, "settings.json"), "rb") as f1, \
            open(os.path.join(r.proj, "settings.example.json"), "rb") as f2:
        same = f1.read() == f2.read()
    ok("D2 settings.json was created, byte for byte settings.example.json, and said so",
       same and "created settings.json (look, interval, sources, paths: see README.md)" in out.split("\n"), out)
    prog_path = os.path.join(r.proj, PROG_REL)
    P = r.py + " " + prog_path
    want = [P + " status", P + " watch"] + five_lines(P) + ["systemctl --user status claude-meter.service",
                                                            P + " genmon"]
    got = copy_lines(out)
    ok("D2 the lines to copy, in this order: status, watch, the five lines of the background counter, the status "
       "line of the service, genmon (python %s and the copy's absolute paths filled in)" % r.py, got == want,
       "\n".join(got))
    lines = out.split("\n")
    pos = [lines.index(INDENT[:3] + x) if INDENT[:3] + x in lines else -1 for x in PANEL_STEPS]
    gpos = lines.index(INDENT + P + " genmon") if INDENT + P + " genmon" in lines else -1
    ok("D2 the panel steps: Add New Items / Generic Monitor, Properties, the Command line, Label off, Period 5 "
       "seconds, in that order; no apt line (the plugin is installed)", -1 not in pos and pos[0] < pos[1] < gpos <
       pos[2] and GENMON_APT not in got, (pos, gpos))
    import re
    words = [w for l in got for w in shlex.split(l)] + re.findall(r"(?:^|(?<=[\s(]))(/[^\s,;()]+)",
                                                                  "\n".join(l for l in lines if l not in got))
    paths_ = [w.rstrip(".:") for w in words if "/" in w and not w.startswith(("~/", "https://")) and w != ">"]
    wrong = [p for p in paths_ if not os.path.isabs(p) or not (os.path.exists(p) or p == "/dev/null")]
    ok("D2 every printed path is absolute and exists (%d paths; ~/.config/... is the owner's to make)" % len(paths_),
       paths_ and not wrong, wrong)
    units = [p for p in tree_paths(r.c.home) if p.endswith("claude-meter.service")] + \
        [p for p in tree_paths(r.c.root) if p.endswith("claude-meter.service")]
    ok("D2 the print-unit line was only printed: no claude-meter.service anywhere under the case folder, no "
       "~/.config in the made-up home", not units and not os.path.exists(os.path.join(r.c.home, ".config")), units)
    # the printed commands work on the copy
    pu = shlex.split(got[3]) if len(got) > 3 else []
    pu = pu[:pu.index(">")] if ">" in pu else pu
    u = subprocess.run(pu or ["false"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                       cwd=r.c.root, env=env, timeout=60)
    unit = u.stdout.decode("utf-8", "replace")
    ex = [l for l in unit.split("\n") if l.startswith("ExecStart=")]
    ok("D2 the printed print-unit command (without '> ...') runs: exit 0, a unit whose ExecStart runs the copy's "
       "program with serve", u.returncode == 0 and "[Service]" in unit and len(ex) == 1
       and shlex.split(ex[0][len("ExecStart="):])[1:] == [prog_path, "serve"], (u.returncode, unit, u.stderr))
    g = subprocess.run(shlex.split(got[-1]) if got else ["false"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       stdin=subprocess.DEVNULL, cwd=r.c.root, env=env, timeout=60)
    gout = g.stdout.decode("utf-8", "replace")
    ok("D2 the printed genmon command runs: exit 0, a <txt> line first", g.returncode == 0 and re.match(
        r"<txt>[^\n<]*</txt>\n", gout) is not None, (g.returncode, gout, g.stderr))
    wait_for(lambda: not count_onces(D_DIR), 20)
    return r, out


def d3_missing(installer, d2):
    print("\nD3 each missing thing, one case each")
    import shlex
    r2, out1 = d2
    # a second run on the D2 copy: the same output, except the settings line
    code, out2, err = r2.run()
    a = [l for l in out1.split("\n") if not l.startswith("created settings.json")]
    b = [l for l in out2.split("\n") if l != "settings.json kept as it is"]
    ok("D3 a second run on the same copy: exit 0, the same output as the first except 'created settings.json' -> "
       "'settings.json kept as it is'", code == 0 and a == b and "settings.json kept as it is" in out2.split("\n"),
       (code, sorted(set(a) ^ set(b))))
    d_common("D3 second run", r2, code, out2, err)

    def case(name, **kw):
        r = DRun(name, installer, **kw)
        code, out, err = r.run()
        d_common("D3 %s" % name, r, code, out, err)
        return r, code, out, copy_lines(out)

    r, code, out, got = case("no_duckdb", duckdb=None)
    ok("D3 no duckdb: exit 1, a PROBLEM line, the exact line %r, then 'run ./install.sh again'; no 'sudo apt install "
       "curl' (curl is present); no count ran (no usage.duckdb)" % CURL_LINE,
       code == 1 and "PROBLEM: the DuckDB command line program was not found" in out and CURL_LINE in got
       and "sudo apt install curl" not in got and "  then run ./install.sh again." in out.split("\n")
       and not os.path.exists(os.path.join(r.proj, "usage.duckdb")), out)
    r, code, out, got = case("no_duckdb_no_curl", duckdb=None, omit=("curl",))
    ok("D3 no duckdb and no curl on PATH: exit 1; 'sudo apt install curl' comes right before %r" % CURL_LINE,
       code == 1 and "sudo apt install curl" in got and CURL_LINE in got
       and got.index("sudo apt install curl") + 1 == got.index(CURL_LINE), out)
    r, code, out, got = case("duckdb_cli_latest", duckdb="cli")
    h = hand_figures(r.c)
    ok("D3 duckdb only at ~/.duckdb/cli/latest/duckdb (the install script's place): found there, exit 0, the week "
       "figure %s" % title_by_hand(h), code == 0 and any(l.startswith("duckdb ") and l.endswith(" at " + r.duckdb)
                                                         for l in out.split("\n"))
       and week_figure(out) == title_by_hand(h), out)
    r, code, out, got = case("no_python3", py=None)
    ok("D3 no python3 on PATH: exit 1, a PROBLEM line and the line 'sudo apt install python3'; no count; the steps "
       "say python3", code == 1 and "PROBLEM: python3 was not found on PATH" in out and "sudo apt install python3"
       in got and week_figure(out) is None and not os.path.exists(os.path.join(r.proj, "usage.duckdb"))
       and any(l.startswith("python3 ") for l in got), out)
    r, code, out, got = case("python3_old", py="old")
    pc = [l for l in calls_of(r.calls) if l.startswith("python3")]
    ok("D3 a python3 that says 3.7.9: exit 1, a PROBLEM line that names 3.7.9 and 3.8; started only with -V",
       code == 1 and any(l.startswith("PROBLEM: ") and "3.7.9" in l and "3.8" in l for l in out.split("\n"))
       and pc == ["python3 -V"], (out, pc))
    r, code, out, got = case("genmon_missing", dpkg="missing")
    ok("D3 the package xfce4-genmon-plugin not installed (dpkg-query exit 1, no output): exit 0, 'not installed', "
       "the exact line %r before the panel steps" % GENMON_APT,
       code == 0 and "PROBLEM" not in out and "(package xfce4-genmon-plugin): not installed" in out
       and GENMON_APT in got and got.index(GENMON_APT) == len(got) - 2, out)
    r, code, out, got = case("no_dpkg_query", omit=("dpkg-query",))
    ok("D3 no dpkg-query: exit 0, 'could not be checked', the line %r as 'if it is not installed'" % GENMON_APT,
       code == 0 and "could not be checked (dpkg-query was not found)" in out and GENMON_APT in got
       and "   If the Generic Monitor plugin is not installed, install it first:" in out.split("\n"), out)
    r, code, out, got = case("no_xfce4_panel", omit=("xfce4-panel",), os_release=False)
    ok("D3 no xfce4-panel: exit 0, the panel item needs the Xfce panel, the terminal command works without it; no "
       "os-release file: the first line is 'Linux'", code == 0 and "PROBLEM" not in out and
       "Xfce panel: not found. The panel item needs the Xfce panel; the terminal command (step 1 below) works "
       "without it." in out.split("\n") and out.split("\n")[0] == "Linux", out)
    r, code, out, got = case("no_systemctl", omit=("systemctl",))
    P = r.py + " " + os.path.join(r.proj, PROG_REL)
    ok("D3 no systemctl: exit 0, said; the one nohup line instead of the five lines and the status line",
       code == 0 and "systemctl: not found" in out and "nohup %s serve >/dev/null 2>&1 &" % P in got
       and not set(five_lines(P) + ["systemctl --user status claude-meter.service"]) & set(got), got)
    r, code, out, got = case("source_missing", claude=False)
    ok("D3 the Claude Code folder missing in the made-up home: exit 0, said plainly, Hermes found, the figure",
       code == 0 and "Claude Code transcripts: not found at %s on this computer; it counts as zero until it "
       "appears" % r.c.projects in out.split("\n") and "Hermes database: found at %s" % r.c.state_db
       in out.split("\n") and week_figure(out) is not None, out)

    # an existing settings.json is kept byte for byte, and what it says is used
    r = DRun("settings_kept", installer, duckdb="tools")
    other = os.path.join(r.c.home, "elsewhere", "state.db")
    text = ('{"look": "text",   "interval": 2,\n "sources": {"claude_code": true, "hermes": true},\n'
            ' "hermes_db": "%s", "duckdb_path": "~/tools/duckdb"}\n' % other).encode("utf-8")
    with open(os.path.join(r.proj, "settings.json"), "wb") as f:
        f.write(text)
    code, out, err = r.run()
    d_common("D3 settings_kept", r, code, out, err)
    with open(os.path.join(r.proj, "settings.json"), "rb") as f:
        kept = f.read() == text
    ok("D3 an existing settings.json is kept byte for byte ('kept as it is'); its duckdb_path (~/tools/duckdb, not a "
       "searched place) is used and its hermes_db (missing) is said", code == 0 and kept
       and "settings.json kept as it is" in out.split("\n") and "duckdb" in out and " at %s" % r.duckdb in out
       and "Hermes database: not found at %s on this computer; it counts as zero until it appears" % other
       in out.split("\n"), (kept, out))

    # nothing optional present and duckdb missing (what the owner sees on a bare machine)
    r = DRun("bare", installer, claude=False, hermes=False, duckdb=None,
             omit=("xfce4-panel", "dpkg-query", "systemctl"))
    code, out, err = r.run()
    info("full output of the run with nothing optional present and duckdb missing:")
    for l in out.split("\n"):
        info("| " + l)
    d_common("D3 bare", r, code, out, err)
    ok("D3 nothing optional present, duckdb missing: exit 1, exactly one PROBLEM (duckdb), the curl line, the nohup "
       "line, the genmon apt line", code == 1 and out.count("PROBLEM:") == 1 and "1 problem(s) above to fix, then "
       "run ./install.sh again." in out and CURL_LINE in copy_lines(out) and GENMON_APT in copy_lines(out)
       and any(l.startswith("nohup ") for l in copy_lines(out)), out)

    # odd folder paths: a space (quoted words; the unit can be made) and a single quote (print-unit refuses it)
    r = DRun("odd_space", installer, folder="my claude meter")
    code, out, err = r.run()
    got = copy_lines(out)
    prog_path = os.path.join(r.proj, PROG_REL)
    gm = [shlex.split(l) for l in got if l.endswith(" genmon")]
    pu = [shlex.split(l) for l in got if " print-unit " in l]
    ok("D3 a folder with a space: exit 0; the genmon line, split with shlex, is exactly [python, program, 'genmon']; "
       "the print-unit line splits to [python, program, 'print-unit', '>', ~/...]",
       code == 0 and gm == [[r.py, prog_path, "genmon"]] and pu == [[r.py, prog_path, "print-unit", ">",
                                                                     "~/.config/systemd/user/claude-meter.service"]],
       got)
    if pu:
        u = subprocess.run(pu[0][:3], stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                           cwd=r.c.root, env=r.env(), timeout=60)
        ok("D3 that print-unit command runs: exit 0, ExecStart holds the folder in double quotes",
           u.returncode == 0 and ('"%s"' % prog_path) in u.stdout.decode("utf-8", "replace"), (u.returncode,
                                                                                                 u.stdout, u.stderr))
    r = DRun("odd_quote", installer, folder="it's \"odd\" meter", duckdb=None)
    code, out, err = r.run()
    got = copy_lines(out)
    prog_path = os.path.join(r.proj, PROG_REL)
    gm = [shlex.split(l) for l in got if l.endswith(" genmon")]
    ok("D3 a folder with a single and a double quote: one line says print-unit refuses it, no print-unit or "
       "systemctl line, the nohup line instead; the genmon line splits to exactly [python, program, 'genmon']",
       "which print-unit refuses" in out and not [l for l in got if "print-unit" in l or "systemctl" in l]
       and any(l.startswith("nohup ") for l in got) and gm == [[r.py, prog_path, "genmon"]], got)
    d_common("D3 odd_quote", r, code, out, err)


def d4_handover(installer, d2):
    print("\nD4 install.sh hands over on Linux; another system stops")
    r, _ = d2
    a = r.run("install.sh")
    b = r.run(INSTALLER_REL)
    ok("D4 made-up uname Linux: bash install.sh gives the same output and exit code as bash linux/install_linux.sh "
       "(exit %s)" % a[0], a == b and a[0] == 0, (a, b))
    r2 = DRun("d4_freebsd", installer, uname="FreeBSD", duckdb=None)
    mode = os.stat(os.path.join(r2.proj, PLUGIN_REL)).st_mode
    code, out, err = r2.run("install.sh")
    ok("D4 made-up uname FreeBSD: install.sh exit 1, one line that names macOS and Linux; the calls file holds only "
       "'uname -s'; no settings.json, no usage.duckdb, the plugin's mode unchanged",
       code == 1 and len(out.strip().split("\n")) == 1 and "macOS" in out and "Linux" in out
       and calls_of(r2.calls) == ["uname -s"] and not os.path.exists(os.path.join(r2.proj, "settings.json"))
       and not os.path.exists(os.path.join(r2.proj, "usage.duckdb"))
       and os.stat(os.path.join(r2.proj, PLUGIN_REL)).st_mode == mode, (code, out, calls_of(r2.calls)))


def d5_macos(installer):
    print("\nD5 macOS unchanged: the old install.sh (backups/linux_before/install.sh) and the new one, the same "
          "copy, the same made-up home, the real uname, standard input /dev/null")
    if sys.platform != "darwin":
        skip("D5 macOS unchanged", "not on macOS")
        return
    if not os.path.isfile(OLD_INSTALL):
        ok("D5 the old install.sh exists at %s" % OLD_INSTALL, False)
        return
    r = DRun("mac", installer, uname=None, duckdb=None)
    r.path = os.pathsep.join([r.fake, "/usr/bin:/bin:/usr/sbin:/sbin"])   # the real uname, sw_vers, xcode-select
    for n in ("sw_vers", "xcode-select"):
        os.remove(os.path.join(r.fake, n))
    proj_install = os.path.join(r.proj, "install.sh")
    local = os.path.join(r.c.home, ".local", "bin")
    info("PATH of these runs: %s (made-up apt, sudo, curl, wget, systemctl, loginctl, defaults first; no duckdb "
         "on it: %s)" % (r.path, shutil.which("duckdb", path=r.path)))

    def both(state):
        outs = []
        for which in (OLD_INSTALL, os.path.join(REPO, "install.sh")):
            shutil.copy2(which, proj_install)
            for n in ("settings.json", "usage.duckdb", "usage.duckdb.wal"):
                if os.path.exists(os.path.join(r.proj, n)) and not (n == "settings.json" and state == "settings"):
                    os.remove(os.path.join(r.proj, n))
            outs.append(r.run("install.sh"))
        return outs

    os.makedirs(local)
    os.symlink(os.path.realpath(DUCKDB), os.path.join(local, "duckdb"))
    old, new = both("duckdb")
    ok("D5 duckdb at ~/.local/bin/duckdb: old and new install.sh give byte-identical output and the same exit code "
       "(%s)" % old[0], old == new and "duckdb v" in old[1], (old, new))
    info("new install.sh, first lines: " + " / ".join(new[1].split("\n")[:5]))
    os.remove(os.path.join(local, "duckdb"))
    old, new = both("none")
    ok("D5 no duckdb in the made-up home's places, none on PATH: the same output (with the PROBLEM line, wording "
       "unchanged) and the same exit code (%s)" % old[0], old == new and old[0] == 1 and
       "PROBLEM: the DuckDB command line program was not found" in old[1], (old, new))
    os.symlink(os.path.realpath(DUCKDB), os.path.join(local, "duckdb"))
    shutil.copy2(os.path.join(r.proj, "settings.example.json"), os.path.join(r.proj, "settings.json"))
    old, new = both("settings")
    ok("D5 settings.json present: the same output ('settings.json kept as it is') and exit code (%s)" % old[0],
       old == new and "settings.json kept as it is" in old[1], (old, new))
    os.remove(os.path.join(local, "duckdb"))
    cli = put_duckdb(r.c, "cli")
    old, new = both("cli")
    ok("D5 the one intended difference: duckdb only at ~/.duckdb/cli/latest/duckdb: the old install.sh reports the "
       "PROBLEM, the new one finds it there and gives exit %s" % new[0],
       "PROBLEM: the DuckDB command line program was not found" in old[1] and old[0] == 1
       and " at %s" % cli in new[1] and "PROBLEM" not in new[1] and new[0] == 0, (old, new))
    starts = calls_of(r.calls)
    ok("D5 the made-up defaults (and apt, sudo, curl, wget, systemctl, loginctl) were never started: calls file %r"
       % starts, not starts, starts)
    ok("D5 the made-up home holds nothing new after the eight runs (only the duckdb places the test made)",
       not [p for p in r.home_new if not (p.startswith(".local") or p.startswith(".duckdb"))], r.home_new)
    info("what the macOS path did on this Mac during these runs (read-only): sw_vers -productVersion, "
         "xcode-select -p, a look at /Applications/SwiftBar.app, /usr/bin/python3 usage_check.py --status on the "
         "copy; chmod +x of the copy's plugin and usage_check.py; settings.json in the copy")


def part_d():
    if not DUCKDB:
        ok("D the duckdb program was found (search order of usage_check.py)", False, "not found")
        return
    global D_BASIC, D_PYBIN
    before = outside_snapshot()
    watched = ("install.sh", "usage_check.py", PLUGIN_REL, PROG_REL, INSTALLER_REL)
    modes = {n: os.stat(os.path.join(REPO, n)).st_mode for n in watched}
    import hashlib
    real_settings = os.path.join(REPO, "settings.json")
    md5 = lambda p: hashlib.md5(open(p, "rb").read()).hexdigest() if os.path.exists(p) else None
    settings_md5 = md5(real_settings)
    installer = os.environ.get(INSTALLER_ENV) or os.path.join(REPO, INSTALLER_REL)
    if installer != os.path.join(REPO, INSTALLER_REL):
        info("%s is set: testing %s instead of %s" % (INSTALLER_ENV, installer, INSTALLER_REL))
    D_BASIC = basic_bin()
    D_PYBIN = python_bin()
    info("how programs are taken away: PATH of a run = the case's made-up programs + %s (links to %s only) + %s "
         "(a link to this Python as python3); a case leaves out a made-up program or the python3 folder, so "
         "command -v really finds nothing" % (D_BASIC, " ".join(sorted(os.listdir(D_BASIC))), D_PYBIN))
    d1_static(installer)
    try:
        d2 = d2_everything(installer)
        d3_missing(installer, d2)
        d4_handover(installer, d2)
        d5_macos(installer)
    finally:
        wait_for(lambda: not count_onces(D_DIR), 20)
        for p in left_behind(D_DIR):
            try:
                os.kill(p[0], 9)
            except OSError:
                pass
    print("\nD6 at the end")
    left = left_behind(D_DIR)
    ok("D6 no process of part D is left", not left, left)
    ok("D6 the real project folder: settings.json unchanged (md5 %s), no status.json (nor .lock, .tmp)" % settings_md5,
       md5(real_settings) == settings_md5 and not [n for n in os.listdir(REPO) if n.startswith("status.json")],
       (md5(real_settings), os.listdir(REPO)))
    now = {n: os.stat(os.path.join(REPO, n)).st_mode for n in watched}
    ok("D6 the file modes of %s are what they were at the start of the part (%s)" % (
        ", ".join(watched), ", ".join("%o" % (m & 0o777) for m in modes.values())), now == modes, (modes, now))
    check_outside("D6 nothing was created outside test_tmp/linux by part D", before)


D_BASIC = D_PYBIN = None


# ------------------------------------------------------------------ part E: the README against the programs

# another README to check instead of README.md (a broken copy, to show that the checks can fail); default the real one
README_ENV = "CLAUDE_METER_TEST_README"
EX_DIR, EX_PY = "/home/you/claude-meter", "/usr/bin/python3"     # the example folder and Python of section 12
EX_P = EX_PY + " " + EX_DIR + "/" + PROG_REL.replace(os.sep, "/")
# E7: the README must say that the Linux part has not run on real Linux. When it has (on a real Xubuntu, with the
# real panel plugin and systemd), this sentence and the E7 check are removed together.
NOT_ON_LINUX = "The Linux part has not been run on real Linux yet"
README_APT_CURL = ("sudo apt install xfce4-genmon-plugin", "sudo apt install python3", CURL_LINE)


def readme_sections(text):
    """-> [(number, title, body)] for every '## N. title' heading (body: up to the next '## ' heading)."""
    heads = list(re.finditer(r"^## (\d+)\. (.*)$", text, re.M))
    out = []
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        out.append((int(m.group(1)), m.group(2).strip(), text[m.end():end]))
    return out


def code_block_lines(body):
    """The non-empty lines inside ``` fences, in order."""
    out, inside = [], False
    for line in body.split("\n"):
        if line.startswith("```"):
            inside = not inside
        elif inside and line.strip():
            out.append(line)
    return out


def load_program_module():
    """linux/claude-meter-linux.py loaded as a module (its main() runs only under __main__)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("claude_meter_linux_e", os.path.join(REPO, PROG_REL))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def part_e():
    global D_DIR, D_BASIC, D_PYBIN
    readme = os.environ.get(README_ENV) or os.path.join(REPO, "README.md")
    if readme != os.path.join(REPO, "README.md"):
        info("%s is set: checking %s instead of README.md" % (README_ENV, readme))
    with open(readme, encoding="utf-8") as f:
        text = f.read()
    secs = readme_sections(text)
    by_num = {n: (t, b) for n, t, b in secs}
    s12 = by_num.get(12, ("", ""))[1]
    mod = load_program_module()
    with open(os.path.join(REPO, PROG_REL), encoding="utf-8") as f:
        prog_src = f.read()
    with open(SCRIPT, encoding="utf-8") as f:
        counter_src = f.read()
    with open(os.path.join(REPO, INSTALLER_REL), encoding="utf-8") as f:
        installer_src = f.read()

    print("\nE1 section numbers")
    nums = [n for n, _, _ in secs]
    ok("E1 the headings '## N.' run from 1 to 14 without a gap or a repeat (%s)" % " ".join(map(str, nums)),
       nums == list(range(1, 15)), nums)
    refs = [int(x) for x in re.findall(r"\bsections? (\d+)", text)]
    ok("E1 every 'section N' in the README names an existing section (%d references: %s)" % (
        len(refs), " ".join(map(str, sorted(set(refs))))), refs and all(r in by_num for r in refs),
       [r for r in refs if r not in by_num])
    keep = re.findall(r"Keep the rules in section (\d+)", text)
    ok("E1 'Keep the rules in section N' points at Contributing (%s)" % keep,
       len(keep) == 1 and by_num.get(int(keep[0]), ("",))[0] == "Contributing", keep)
    ok("E1 section 12 is 'Linux (Xubuntu)'", by_num.get(12, ("",))[0] == "Linux (Xubuntu)", by_num.get(12))

    print("\nE2 the commands and options of linux/claude-meter-linux.py")
    subs = mod.parser()._subparsers._group_actions[0].choices      # the program's own parser: name -> parser
    opts = {n: {s for a in p._actions for s in a.option_strings} - {"-h", "--help"} for n, p in subs.items()}
    user = [n for n, h, _, _ in mod.COMMANDS if not h.startswith("(started by")]
    named = re.findall(r"claude-meter-linux\.py ([a-z][a-z-]*)", text)
    ok("E2 every command name after 'claude-meter-linux.py' in the README is a command of the program (%d places; "
       "commands: %s)" % (len(named), " ".join(subs)), named and all(n in subs for n in named),
       sorted(set(n for n in named if n not in subs)))
    missing = [n for n in user if "claude-meter-linux.py " + n not in s12]
    ok("E2 every user command (%s; not count-once) appears in section 12 as 'claude-meter-linux.py <command>'"
       % " ".join(user), not missing and "count-once" not in user, missing)
    wrong = []
    for line in text.split("\n"):
        for m in re.finditer(r"claude-meter-linux\.py ([a-z][a-z-]*)([^`]*)", line):
            for o in re.findall(r"(?<![\w-])(--[a-z][a-z-]*)", m.group(2)):
                if m.group(1) in opts and o not in opts[m.group(1)]:
                    wrong.append("%s %s" % (m.group(1), o))
    ok("E2 every --option written after a command on those lines is an option of that command", not wrong, wrong)
    common = sorted(set.intersection(*[opts[n] for n in user]))
    every = re.search(r"Every command takes ((?:`--[a-z-]+`(?:, | and )?)+)", s12)
    listed = re.findall(r"`(--[a-z-]+)`", every.group(1)) if every else []
    ok("E2 'Every command takes ...' in section 12 lists the options all user commands share, each once, in any "
       "order (%s)" % " ".join(common), sorted(listed) == common and len(set(listed)) == len(listed), (listed, common))
    also = re.findall(r"((?:`[a-z-]+`(?:, | and )?)+) also takes? `(--[a-z-]+)`", s12)
    bad_also = []
    for who, o in also:
        names = re.findall(r"`([a-z-]+)`", who)
        have = [n for n in user if o in opts[n]]
        if names != have:
            bad_also.append((o, names, have))
    ok("E2 '... also take --interval / --status-file' name exactly the user commands that have them (%s)" %
       "; ".join("%s: %s" % (o, " ".join(re.findall(r"`([a-z-]+)`", w))) for w, o in also),
       len(also) == 2 and not bad_also, (also, bad_also))
    own = {"status": ["--short", "--json"], "genmon": ["--no-click"]}
    nowhere = [o for n, os_ in own.items() for o in os_ if o not in opts[n] or "`%s`" % o not in s12]
    ok("E2 --short, --json (status) and --no-click (genmon) are options of the program and named in section 12",
       not nowhere, nowhere)

    print("\nE3 the copy-paste lines of section 12 = the lines linux/install_linux.sh prints (everything present)")
    old = D_DIR, D_BASIC, D_PYBIN
    try:
        D_DIR = os.path.join(TMP, "E", "bin")
        os.makedirs(D_DIR)
        D_BASIC, D_PYBIN = basic_bin(), python_bin()
        r = DRun("install", os.path.join(REPO, INSTALLER_REL), part="E")
        code, out, err = r.run()
    finally:
        D_DIR, D_BASIC, D_PYBIN = old
    real_p = r.py + " " + os.path.join(r.proj, PROG_REL)
    got = [l.replace(real_p, EX_P) for l in copy_lines(out)]
    blocks = code_block_lines(s12)
    ok("E3 the installer ran: exit 0, no PROBLEM line (made-up uname Linux, every part present)",
       code == 0 and "PROBLEM" not in out, (code, out, err))
    ok("E3 the code blocks of section 12 (%d lines) are exactly the installer's lines to copy, with the example "
       "folder %s and Python %s in place of the copy's" % (len(blocks), EX_DIR, EX_PY), blocks == got,
       "\n  README:    %s\n  installer: %s" % ("\n             ".join(blocks), "\n             ".join(got)))
    steps = [l.strip() for l in out.split("\n") if l.startswith("   ") and not l.startswith(INDENT)
             and not l.strip().startswith(("Run these", "To look", "Install the", "If the"))]
    flat = " ".join(s12.split())
    lost = [s for s in steps if s not in flat and (s[0].lower() + s[1:]) not in flat]
    ok("E3 the panel steps the installer prints are in section 12 word for word (%d: %s)" % (
        len(steps), " | ".join(steps)), steps and not lost, lost)
    noh = re.findall(r'cmd "(nohup \$P serve[^"]*)"', installer_src)
    noh = [x.replace("$P", EX_P) for x in noh]
    ok("E3 the line without systemctl (%s) is in section 12 as the installer prints it" % noh,
       len(noh) == 1 and "`%s`" % noh[0] in s12, noh)

    print("\nE4 the apt and curl lines")
    for line in README_APT_CURL:
        ok("E4 `%s`: in the README and printed by linux/install_linux.sh, character for character" % line,
           "`%s`" % line in text and "cmd '%s'" % line in installer_src,
           ("`%s`" % line in text, "cmd '%s'" % line in installer_src))

    print("\nE5 the places searched for duckdb")
    para = [l for l in by_num.get(4, ("", ""))[1].split("\n") if l.startswith("**Where `duckdb` is looked for**")]
    spans = re.findall(r"`([^`]+)`", para[0]) if len(para) == 1 else []
    places = [s for s in spans if s.endswith("/duckdb")]
    order = [s for s in spans if s in ("duckdb_path", "CLAUDE_METER_DUCKDB") or s.endswith("/duckdb") or s == "PATH"]
    ok("E5 section 4 names the places in the order of usage_check.py: duckdb_path, CLAUDE_METER_DUCKDB, %s, PATH"
       % ", ".join(duckdb_places()), places == duckdb_places() and order == ["duckdb_path", "CLAUDE_METER_DUCKDB"]
       + duckdb_places() + ["PATH"], order)
    s12_paths = [s for s in re.findall(r"`([^`]+)`", s12) if s.endswith("/duckdb") and " " not in s]
    odd = [s for s in s12_paths if s not in duckdb_places() and s != "~/.duckdb/cli/<version>/duckdb"]
    ok("E5 every duckdb path in section 12 (%s) is a searched place or the install script's version folder"
       % ", ".join(s12_paths), not odd, odd)

    print("\nE6 environment variables and exit codes")
    names = sorted(set(re.findall(r"\bCLAUDE_METER_[A-Z_]+\b", s12)))
    unread = [n for n in names if '"%s"' % n not in prog_src and '"%s"' % n not in counter_src]
    ok("E6 every variable named in section 12 (%s) is read by claude-meter-linux.py or usage_check.py"
       % " ".join(names), names and not unread, unread)
    reads = [e for _, e in mod.OVERRIDES] + [mod.STATUS_ENV]
    ok("E6 every variable claude-meter-linux.py reads (%s) is named in section 12" % " ".join(reads),
       all(e in names for e in reads), [e for e in reads if e not in names])
    norm = lambda s: " ".join(s.replace("`", "").split())
    doc = norm(re.search(r"Exit codes: (.*?)\n\n", mod.__doc__, re.S).group(1))
    line = [l for l in s12.split("\n") if l.startswith("**Exit codes**: ")]
    rd = norm(line[0][len("**Exit codes**: "):]) if len(line) == 1 else ""

    def codes(s):
        tail = re.search(r"genmon always exits 0: .*$", s)
        head = s[:tail.start()].rstrip(" .") if tail else s
        return {int(m.group(1)): m.group(2) for m in re.finditer(r"(\d+) ([^;]*)", head)}, tail and tail.group(0)
    dc, dt = codes(doc)
    rc, rt = codes(rd)
    differ = [n for n in dc if rc.get(n) != dc[n]]
    ok("E6 the exit codes 0, 1, 2 and the genmon sentence of section 12 are the docstring's word for word",
       rd and not differ and dt == rt and sorted(dc) == [0, 1, 2], (differ, rc, dc, rt, dt))
    more = [n for n in rc if n not in dc]
    ok("E6 every further exit code in section 12 (%s) is returned in the program's code" % more,
       all(re.search(r"return %d\b" % n, prog_src) for n in more), more)

    print("\nE7 the README says the Linux part has not run on real Linux")
    s11 = by_num.get(11, ("", ""))[1]
    ok("E7 '%s' in section 12, and in section 11 with the date 2026-12-19" % NOT_ON_LINUX,
       NOT_ON_LINUX in s12 and NOT_ON_LINUX in s11 and "2026-12-19" in s11)


PARTS = {"A": part_a, "B": part_b, "C": part_c, "D": part_d, "E": part_e}


def main(argv):
    only = [a.upper() for a in argv] or sorted(PARTS)
    unknown = [p for p in only if p not in PARTS]
    if unknown:
        print("unknown part(s) %s; parts: %s" % (", ".join(unknown), " ".join(sorted(PARTS))))
        return 2
    print("python %s (%s) | duckdb %s | %s | repository %s" % (sys.version.split()[0], PY, DUCKDB, sys.platform, REPO))
    dropped = sorted(k for k in CLEAN if k in os.environ)
    if dropped:
        print("left out of the environment of every run: " + ", ".join(dropped))
    for p in only:
        t0, n_fails = time.time(), len(FAILS)
        folder = os.path.join(TMP, p)
        if os.path.exists(folder):
            shutil.rmtree(folder)
        os.makedirs(os.path.join(TMP, "tmpdir"), exist_ok=True)
        os.makedirs(folder)
        PARTS[p]()
        print("\npart %s: %.0f s" % (p, time.time() - t0))
        if len(FAILS) == n_fails:
            shutil.rmtree(folder)
    if SKIPS:
        print("skipped: " + "; ".join(SKIPS))
    print(("\n%d failed:\n  " % len(FAILS) + "\n  ".join(FAILS)) if FAILS else "\nALL PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
