#!/usr/bin/env python3
"""Build a made-up home folder for the public tests: HOME/.claude/projects (Claude Code transcripts) and
HOME/.hermes/state.db (a small Hermes database with the two tables the meter reads). Every id, model and token
count is made up.

The meter recounts only the last 7 days, so the transcript files in tests/fixture/projects hold times as
'@W+H:MM' / '@W-H:MM': hours and minutes after (or before) the start of the CURRENT week, Friday 06:00 local
time. This script writes them as real times (UTC, as Claude Code writes them).

  build_fixture.py HOME [--only claude_code|hermes|both]      (default both)

Hand sums (dollars per million tokens from tests/fixture/prices.csv; tokens from the files):
  this week, Claude Code, counted and priced:
    msg_fixture_A2  test-model-a main      1000*2 + 2000*2.5 + 100000*0.2 + 5000*10 = 77000  -> 0.077
    msg_fixture_A3  test-model-a main      10000*4 (1 hour write) + 1000*10        = 50000  -> 0.050
    msg_fixture_S1  test-model-b subagent  2000*1 + 4000*2 + 50000*0.1 + 3000*5    = 30000  -> 0.030
                                                                         Claude Code total 0.157
    msg_fixture_A4  test-model-off (counted = no): 1000*3 + 1000*15 = 18000 -> 0.018, left out of the total
    msg_fixture_A5  test-model-nameless: no price (the total is incomplete)
  this week, Hermes (cache writes at the 1 hour price):
    session fixture-h1 (main, tm-a = test-model-a)  1000*2 + 10000*0.2 + 5000*4 + 2000*10 = 44000 -> 0.044
    session fixture-h2 (subagent, test-model-b)     2000*1 + 1000*2 + 1000*5             =  9000 -> 0.009
                                                                         Hermes total 0.053
  the week: 0.157 + 0.053 = 0.210
  last week (before Friday 06:00): msg_fixture_A1 (05:59) 1000*2 + 1000*10 = 0.012; msg_fixture_S2 1000*1 +
    2000*5 = 0.011; together 0.023
  duplicates: msg_fixture_A2 twice (the first line a partial with 10 output tokens: the larger one counts);
    msg_fixture_S1 twice, the same line
"""
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))


def week_start(now=None):
    """The start of the current week: the last Friday 06:00 local time at or before now (naive local time)."""
    now = now or datetime.now()
    ws = (now - timedelta(days=(now.weekday() - 4) % 7)).replace(hour=6, minute=0, second=0, microsecond=0)
    return ws - timedelta(days=7) if ws > now else ws


def at(ws, sign, h, m):
    t = ws + (1 if sign == "+" else -1) * timedelta(hours=int(h), minutes=int(m))
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"), t


def build_claude(home, ws):
    src = os.path.join(HERE, "projects")
    dst_root = os.path.join(home, ".claude", "projects")
    for d, _, names in os.walk(src):
        for n in names:
            if not n.endswith(".jsonl"):
                continue
            rel = os.path.relpath(os.path.join(d, n), src)
            out = os.path.join(dst_root, rel)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with open(os.path.join(d, n)) as f:
                text = f.read()
            text = re.sub(r"@W([+-])(\d+):(\d\d)", lambda m: at(ws, *m.groups())[0], text)
            with open(out, "w") as f:
                f.write(text)
    return dst_root


HERMES_ROWS = [  # session, source, model, calls, input, output, cache read, cache write, first, last (after W)
    ("fixture-h1", "cli", "tm-a", 3, 1000, 2000, 10000, 5000, (0, 10), (0, 20)),
    ("fixture-h2", "subagent", "test-model-b", 2, 2000, 1000, 0, 1000, (0, 11), (0, 21)),
]


def build_hermes(home, ws):
    path = os.path.join(home, ".hermes", "state.db")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        os.remove(path)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT)")
    con.execute("CREATE TABLE session_model_usage (session_id TEXT, model TEXT, billing_provider TEXT, "
                "billing_base_url TEXT, billing_mode TEXT, task TEXT, api_call_count INTEGER, input_tokens INTEGER, "
                "output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER, first_seen REAL, "
                "last_seen REAL)")
    for sid, source, model, n, i, o, cr, cw, fs, ls in HERMES_ROWS:
        con.execute("INSERT INTO sessions VALUES (?, ?)", (sid, source))
        con.execute("INSERT INTO session_model_usage VALUES (?, ?, 'made-up-provider', '', 'api', '', ?, ?, ?, ?, ?, ?, ?)",
                    (sid, model, n, i, o, cr, cw, (ws + timedelta(hours=fs[0], minutes=fs[1])).timestamp(),
                     (ws + timedelta(hours=ls[0], minutes=ls[1])).timestamp()))
    con.commit()
    con.close()
    return path


def hermes_more(path, ws):
    """Hermes keeps running counters: session fixture-h1 makes one more request (1000 input, 1000 output tokens,
    1000*2 + 1000*10 = 12000 -> 0.012), last seen at W+0:40."""
    con = sqlite3.connect(path)
    con.execute("UPDATE session_model_usage SET api_call_count = api_call_count + 1, input_tokens = input_tokens + 1000, "
                "output_tokens = output_tokens + 1000, last_seen = ? WHERE session_id = 'fixture-h1'",
                ((ws + timedelta(minutes=40)).timestamp(),))
    con.commit()
    con.close()


def main(argv):
    if not argv or argv[0].startswith("-"):
        sys.stderr.write(__doc__)
        return 2
    home, only = os.path.abspath(argv[0]), argv[argv.index("--only") + 1] if "--only" in argv else "both"
    ws = week_start()
    if only in ("claude_code", "both"):
        print("Claude Code transcripts:", build_claude(home, ws))
    if only in ("hermes", "both"):
        print("Hermes database:", build_hermes(home, ws))
    print("current week starts", ws.strftime("%Y-%m-%d %H:%M"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
