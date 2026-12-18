#!/usr/bin/env python3
"""Public tests: need nothing outside this repository except Python 3 and the duckdb program (the meter needs it
too). Every figure comes from the made-up data in tests/fixture (see the hand sums in tests/fixture/build_fixture.py).
Nothing in ~/.claude or ~/.hermes is opened: every run gets its own made-up home, database and settings file in
test_tmp/public (removed at the end, kept when a test fails).

  python3 tests/test_public.py          exit 0 when every test passes

Covers: totals equal tokens times prices by hand; each response counted once; a second refresh changes nothing;
the Friday 06:00 boundary; Hermes counter increases; a model with counted = no; a model without a price; each
source switched off and on; a source not installed; a check agrees with the counter; the first run notes the week
counting started in; the plugin prints a valid menu in both looks.
"""
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(REPO, "tests", "fixture")
SCRIPT = os.path.join(REPO, "usage_check.py")
PLUGIN = os.path.join(REPO, "plugin", "claude-meter.py")
TMP = os.path.join(REPO, "test_tmp", "public")
PY = sys.executable
sys.path.insert(0, FIX)
import build_fixture  # noqa: E402

FAILS = []


def ok(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)))
    if not cond:
        FAILS.append(name)


def near(a, b):
    return a is not None and abs(a - b) < 1e-9


def find_duckdb():
    """The same search order as usage_check.py (without settings.json)."""
    for p in [os.environ.get("CLAUDE_METER_DUCKDB")] + [os.path.expanduser(x) for x in
              ("~/.local/bin/duckdb", "/opt/homebrew/bin/duckdb", "/usr/local/bin/duckdb")]:
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return shutil.which("duckdb")


DUCKDB = find_duckdb()
ENV = {k: v for k, v in os.environ.items() if k not in ("AI_AGENT", "CLAUDE_METER_SETTINGS")}


class Case:
    """One made-up home (HOME/.claude/projects, HOME/.hermes/state.db), one database, one settings file."""
    def __init__(self, name, claude=True, hermes=True):
        self.root = os.path.join(TMP, name)
        os.makedirs(self.root)
        self.home = os.path.join(self.root, "home")
        self.ws = build_fixture.week_start()
        if claude:
            build_fixture.build_claude(self.home, self.ws)
        if hermes:
            build_fixture.build_hermes(self.home, self.ws)
        self.db = os.path.join(self.root, "usage.duckdb")
        self.settings = os.path.join(self.root, "settings.json")
        self.put()

    def put(self, claude_code=True, hermes=True, look="text", **extra):
        s = {"look": look, "interval": 0.5, "sources": {"claude_code": claude_code, "hermes": hermes},
             "claude_code_folder": os.path.join(self.home, ".claude", "projects"),
             "hermes_db": os.path.join(self.home, ".hermes", "state.db")}
        s.update(extra)
        with open(self.settings + ".tmp", "w") as f:
            json.dump(s, f)
        os.replace(self.settings + ".tmp", self.settings)

    def run(self, *a):
        return subprocess.run([PY, SCRIPT, "--db", self.db, "--settings", self.settings,
                               "--prices", os.path.join(FIX, "prices.csv"),
                               "--model-names", os.path.join(FIX, "model_names.csv")] + list(a),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, env=ENV)

    def status(self):
        r = self.run("--status")
        return json.loads(r.stdout)

    def sql(self, q):
        r = subprocess.run([DUCKDB, "-readonly", "-json", self.db, "-c", q], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, universal_newlines=True, env=ENV)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout or "[]")


def stable(d):
    return {k: v for k, v in d.items() if k not in ("time", "hours_left")}


def test_counting():
    print("\n1 counting, against the hand sums")
    c = Case("counting")
    d = c.status()
    ok("status ok, no error", d["ok"] and d["error"] is None, d.get("error"))
    ok("Claude Code this week = 0.077 + 0.050 + 0.030 = 0.157", near(d["usd_claude_code"], 0.157), d["usd_claude_code"])
    ok("Hermes this week = 0.044 + 0.009 = 0.053", near(d["usd_hermes"], 0.053), d["usd_hermes"])
    ok("the week = 0.210", near(d["usd"], 0.210), d["usd"])
    ok("main 0.127 + 0.044 = 0.171, subagents 0.030 + 0.009 = 0.039",
       near(d["usd_main"], 0.171) and near(d["usd_subagents"], 0.039), (d["usd_main"], d["usd_subagents"]))
    ok("by kind: input 0.002+0.002+0.002+0.002 = 0.008, output 0.05+0.01+0.015+0.02+0.005 = 0.100",
       near(d["usd_input"], 0.008) and near(d["usd_output"], 0.100), (d["usd_input"], d["usd_output"]))
    bm = {(m["source"], m["side"], m["model"]): m for m in d["by_model"]}
    ok("each response once: msg_fixture_A2 (2 lines) and A3 = 2 responses of test-model-a, main",
       bm[("claude_code", "main", "test-model-a")]["responses"] == 2, bm.get(("claude_code", "main", "test-model-a")))
    ok("each response once: msg_fixture_S1 (2 equal lines) = 1 response of test-model-b, subagents",
       bm[("claude_code", "subagent", "test-model-b")]["responses"] == 1)
    ok("the larger of the two msg_fixture_A2 lines counts (5000 output tokens, not 10): test-model-a main 0.127",
       near(bm[("claude_code", "main", "test-model-a")]["usd"], 0.127))
    rows = c.sql("SELECT count(*) AS n, count(DISTINCT message_id) AS ids FROM seen_responses")
    ok("seen_responses: 7 rows, 7 distinct message ids (9 assistant lines in the files)",
       rows[0]["n"] == 7 and rows[0]["ids"] == 7, rows)
    ok("model with counted = no: test-model-off 0.018 listed as not counted and left out of the week",
       [(m["model"], round(m["usd"], 6)) for m in d["not_counted"]] == [("test-model-off", 0.018)]
       and near(d["usd_not_counted"], 0.018), d["not_counted"])
    ok("model without a price: test-model-nameless, total marked incomplete, its dollars empty",
       d["unpriced"] == ["test-model-nameless"] and d["incomplete"] is True
       and bm[("claude_code", "main", "test-model-nameless")]["usd"] is None, d["unpriced"])

    w = c.sql("SELECT strftime(week_start_of(hour), '%Y-%m-%d %H:%M') AS ws, sum(usd) AS cc, "
              "sum(responses)::INTEGER AS n FROM hours_flagged WHERE source = 'claude_code' AND counted "
              "AND usd IS NOT NULL GROUP BY 1 ORDER BY 1")   # the view weeks rounds to cents
    prev = (c.ws - build_fixture.timedelta(days=7)).strftime("%Y-%m-%d %H:%M")
    got = {r["ws"]: r for r in w}
    ok("Friday boundary: Friday 05:59 (msg_fixture_A1) and W-2:00 (S2) in the week from %s: 0.012 + 0.011 = 0.023" % prev,
       prev in got and near(got[prev]["cc"], 0.023) and got[prev]["n"] == 2, w)
    ok("Friday boundary: Friday 06:01 (msg_fixture_A2) in this week from %s" % c.ws.strftime("%Y-%m-%d %H:%M"),
       c.ws.strftime("%Y-%m-%d %H:%M") in got and near(got[c.ws.strftime("%Y-%m-%d %H:%M")]["cc"], 0.157))
    notes = c.sql("SELECT note FROM week_notes")
    ok("first run notes when counting started on this install (one note)", len(notes) == 1 and
       notes[0]["note"].startswith("counting on this install started at"), notes)

    before = c.sql("SELECT * FROM hours ORDER BY ALL")
    r1, r2 = c.run("--refresh"), c.run("--refresh")
    after = c.sql("SELECT * FROM hours ORDER BY ALL")
    ok("two more refreshes change nothing (hours equal; the second says nothing new)",
       before == after and "nothing new" in r2.stdout, (r1.stdout, r2.stdout))
    ok("--status after them is the same", stable(c.status()) == stable(d))

    build_fixture.hermes_more(os.path.join(c.home, ".hermes", "state.db"), c.ws)
    d2 = c.status()
    ok("Hermes increase: one more request of fixture-h1 adds 1000*2 + 1000*10 = 0.012: Hermes 0.065, week 0.222",
       near(d2["usd_hermes"], 0.065) and near(d2["usd"], 0.222), (d2["usd_hermes"], d2["usd"]))
    inc = c.sql("SELECT sum(api_call_count)::INTEGER AS n FROM hermes_increases")
    ok("the Hermes ledger holds 3 + 2 + 1 = 6 requests", inc[0]["n"] == 6, inc)

    out = c.run()
    d3 = c.status()
    ok("a check (plain run) agrees with the counter: stored week 0.222, agrees with hours",
       out.returncode == 0 and d3["last_check"] and near(round(d3["last_check"]["usd_week"], 6), 0.222)
       and d3["last_check"]["agrees_with_hours"] is True, (out.stdout, out.stderr, d3["last_check"]))
    return c


def test_sources(c):
    print("\n2 sources switched off and on")
    full = c.status()
    for src, other in (("hermes", "claude_code"), ("claude_code", "hermes")):
        c.put(**{src: False})
        d = c.status()
        ok("%s off: the week loses exactly usd_%s (%.3f - %.3f = %.3f)" % (src, src, full["usd"], full["usd_" + src],
           d["usd"]), near(d["usd"], full["usd"] - full["usd_" + src]) and d["usd_" + src] is None
           and near(d["usd_" + other], full["usd_" + other]) and d["ok"], d)
        ok("%s off: no by-model line of it, sources says on false" % src,
           all(m["source"] != src for m in d["by_model"]) and d["sources"][src]["on"] is False)
        out = c.run()
        d2 = c.status()
        ok("%s off: a check covers only the other source, stores which, agrees with the counter" % src,
           out.returncode == 0 and near(round(d2["last_check"]["usd_week"], 6), round(d["usd"], 6))
           and d2["last_check"]["agrees_with_hours"] is True
           and c.sql("SELECT source FROM checks ORDER BY check_id DESC LIMIT 1")[0]["source"] == other,
           (out.stdout, d2["last_check"]))
        c.put()
        d = c.status()
        ok("%s on again: the week is back, no rebuild (%.3f)" % (src, d["usd"]), near(d["usd"], full["usd"]))
    c.put(claude_code=False, hermes=False)
    d = c.status()
    ok("both off: the week is 0.00, ok", near(d["usd"], 0) and d["ok"], d)
    c.put()


def test_not_installed():
    print("\n3 a source that is on but not installed (counts as zero, not an error)")
    c = Case("no_hermes", hermes=False)
    d = c.status()
    ok("no state.db: ok, Hermes 0, found false, Claude Code 0.157", d["ok"] and d["error"] is None and
       near(d["usd_hermes"], 0) and d["sources"]["hermes"]["found"] is False and near(d["usd_claude_code"], 0.157), d)
    c = Case("no_claude", claude=False)
    d = c.status()
    ok("no ~/.claude/projects: ok, Claude Code 0, found false, Hermes 0.053", d["ok"] and near(d["usd_claude_code"], 0)
       and d["sources"]["claude_code"]["found"] is False and near(d["usd_hermes"], 0.053), d)
    c = Case("empty_home", claude=False, hermes=False)
    d = c.status()
    ok("neither: ok, the week 0.00", d["ok"] and near(d["usd"], 0), d)
    return c


def plugin_menu(c, look, seconds=12):
    """Run the plugin with this case's settings; -> its first full menu (one with 'This week')."""
    env = dict(ENV, CLAUDE_METER_SETTINGS=c.settings, CLAUDE_METER_DB=c.db,
               CLAUDE_METER_PRICES=os.path.join(FIX, "prices.csv"),
               CLAUDE_METER_MODEL_NAMES=os.path.join(FIX, "model_names.csv"))
    p = subprocess.Popen([PY, PLUGIN], stdout=subprocess.PIPE, env=env)
    buf, end = b"", time.time() + seconds
    try:
        while time.time() < end:
            r, _, _ = select.select([p.stdout], [], [], 0.5)
            if r:
                buf += os.read(p.stdout.fileno(), 65536)
                for v in reversed(buf.decode().split("~~~\n")[:-1] if b"~~~\n" in buf else []):
                    if "\nThis week " in v:
                        return v.split("\n")
    finally:
        p.send_signal(signal.SIGTERM)
        p.wait(10)
    for v in reversed(buf.decode().split("~~~\n")):
        if "\nThis week " in v:
            return v.rstrip("\n").split("\n")
    return buf.decode().split("\n")


def test_plugin(c):
    print("\n4 the plugin prints a valid menu in both looks")
    import base64
    for look in ("text", "wheels"):
        c.put(look=look)
        v = [l for l in plugin_menu(c, look) if l]
        title = v[0] if v else ""
        if look == "text":
            good = title.startswith("$0.2") and title.endswith("| font=Menlo size=13")
        else:
            png = base64.b64decode(title.split("image=", 1)[1]) if "image=" in title else b""
            good = png[:8] == b"\x89PNG\r\n\x1a\n"
        ok("%s: title %s" % (look, title[:40]), good, title[:80])
        ok("%s: '---' after the title, then This week, Count lines ticked, Check now last" % look,
           len(v) > 3 and v[1] == "---" and any(l.startswith("This week $0.2") for l in v)
           and any(l.startswith("Count Claude Code | checked=true bash=") for l in v)
           and any(l.startswith("Count Hermes | checked=true bash=") for l in v) and v[-1].startswith("Check now | bash="),
           v)
        ok("%s: every line is text or text | key=value parameters" % look,
           all(l == "---" or " | " not in l or all("=" in kv for kv in l.split(" | ", 1)[1].split()) for l in v[1:]))
    c.put(look="text", hermes=False)
    v = plugin_menu(c, "text")
    ok("Hermes off: no 'Hermes $' line, 'Count Hermes' without the tick, no Hermes cache write note",
       not any(l.startswith("Hermes ") for l in v) and any(l.startswith("Count Hermes | bash=") for l in v), v)
    c.put(look="text")
    cmd = [PY, PLUGIN, "--set-source", "hermes", "off", "--settings", c.settings]
    r = subprocess.run(cmd, env=ENV)
    s = json.load(open(c.settings))
    ok("the 'Count Hermes' command switches it off and keeps every other key",
       r.returncode == 0 and s["sources"] == {"claude_code": True, "hermes": False} and s["look"] == "text"
       and "hermes_db" in s, s)
    subprocess.run([PY, PLUGIN, "--set-source", "hermes", "on", "--settings", c.settings], env=ENV)
    ok("and on again", json.load(open(c.settings))["sources"]["hermes"] is True)


def test_plugin_not_found(c):
    c.put(look="text")
    v = plugin_menu(c, "text")
    ok("nothing installed: title $0.00, 'Claude Code: not found on this Mac' and 'Hermes: not found on this Mac'",
       v[0].startswith("$0.00 ") and any(l.startswith("Claude Code: not found on this Mac |") for l in v)
       and any(l.startswith("Hermes: not found on this Mac |") for l in v), v)
    c.put(look="text", claude_code=False, hermes=False)
    v = plugin_menu(c, "text")
    ok("both off: title $0.00, the dropdown says no source is switched on",
       v[0].startswith("$0.00 ") and any(l.startswith("No source is switched on") for l in v), v)


def main():
    if not DUCKDB:
        print("the duckdb program was not found (see README.md, Install)")
        return 1
    if os.path.exists(TMP):
        shutil.rmtree(TMP)
    os.makedirs(TMP)
    print("python", sys.version.split()[0], "| duckdb", DUCKDB)
    c = test_counting()
    test_sources(c)
    e = test_not_installed()
    test_plugin(c)
    test_plugin_not_found(e)
    print("\n%d failed" % len(FAILS) if FAILS else "\nALL PASS")
    if not FAILS:
        shutil.rmtree(TMP)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
