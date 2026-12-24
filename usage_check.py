#!/usr/bin/env python3
"""Claude Code and Hermes usage at API prices, kept by the hour in usage.duckdb.
  python3 usage_check.py                                # refresh the hours, then store one check
  python3 usage_check.py --cutoff 2026-12-18T06:00:00   # check as of a past local time (hours untouched)
  python3 usage_check.py --refresh                      # refresh the hours only, store no check
  python3 usage_check.py --rebuild                      # forget offsets and seen responses, read every
                                                        # transcript again, rebuild the hours of the window
  python3 usage_check.py --status                       # refresh once, print one line of JSON with this week's figures
  python3 usage_check.py --watch [--interval 1.5]       # stay running; print that line again whenever it changes
  --db PATH, --root PATH, --hermes-db PATH              # another database / transcript root / Hermes state.db
Hermes profiles: besides the main state.db, every profiles/<name>/state.db in the same folder is read (read-only,
same two tables), unless settings.json has "hermes_profiles": false. A profile row is stored under the session id
"<name>/<session id>" (Hermes session ids hold no "/", nor can a folder name), so the same session id in two
databases is two rows; the main database's rows keep their plain session id, as before. A profile database that
cannot be read is skipped and named once per process (stderr in --status / --watch); the rest is counted.
The transcripts are only read (open mode "rb" / "r"); the Hermes state.db is opened read-only (sqlite
URI mode=ro) and only its tables sessions and session_model_usage are read. Prices come only from
prices.csv, in dollars per million tokens; a model missing from prices.csv gets empty dollar cells.

Checks (plain run and --cutoff) are written only when run by hand; --refresh never writes to checks or
check_rows (it only adds their columns once). A check recounts Claude Code from the transcripts in full,
independently of hours, and takes Hermes from the ledger hermes_increases up to the cutoff. It stores one
row in checks and rows per week_start, day, source, side and model in check_rows. The columns of the
window (window_first_day .. responses, usd_window, usd_cutoff_day) stay Claude Code figures, as before
step 4. usd_week_* cover week_start (the Friday 06:00 week of the last counted moment) up to the cutoff.
agrees_with_hours compares the check's own Claude Code recount with the table hours over the same whole
hours: from week_start to the start of the cutoff's hour.

Refresh: each transcript file's read position (bytes_read, inode, size, mtime, hash of its first
bytes) is kept in table transcript_files, so a refresh reads only the complete lines added since.
A file that shrank or was replaced is read again from the start. Each response is counted once by
message id in table seen_responses (the line with the largest output_tokens wins). The hours from
local midnight 7 days before today onward (the "window") are recomputed from seen_responses on every
refresh; older hours are frozen. Offsets, seen responses and hours are written in one transaction.

Hermes (same refresh, same transaction): state.db keeps running counters per (session, model, billing
provider, base url, billing mode, task). Table hermes_sessions keeps the last counters the meter saw.
When a counter is higher, the increase goes into the ledger hermes_increases, booked in the local hour
of the row's last_seen, and marked approximate when the stretch it covers (from the later of the
previous time the meter saw the row and the row's first_seen, to last_seen) crosses an hour boundary.
A row first seen with last_seen before the window only has its counters stored. A lower counter
books nothing and becomes the new base. The ledger is never pruned; the Hermes hours of the window
(and any hour that got a new ledger row) are recomputed from it. Hermes model names are mapped to
price keys by model_names.csv; Hermes cache writes are priced at the 1 hour cache write price.

Counted (step 6): prices.csv has a column counted (yes / no; empty or missing means yes). hours keeps every model
with its tokens and dollars; the flag is applied when the views are read (view hours_flagged joins prices on
price_key = hours.model), so a change of yes / no takes effect at the next refresh for every week, without
--rebuild. Totals (weeks, current_week, the usd_week columns of a new check) leave not counted models out.
A refresh puts prices.csv in the table prices again whenever prices.csv or model_names.csv changed (an md5 of
both files is kept as the comment of the table prices).

Profiles switched off ("hermes_profiles": false): profile databases are not read, and the Hermes hours are computed
from the ledger without profile rows (the switch is kept as the row ('hermes_profiles', false) in source_switches;
at a change every hour holding a profile ledger row is recomputed). The ledger keeps the rows, so switching back on
brings them back.

Claude limits ("claude_limits" in settings.json, on unless false): --status and --watch also carry the percent used
and reset times of the Claude subscription, as Claude Code's /usage shows them; see "the Claude subscription's own
limits" below. This is the only part that causes a network request, and Claude Code makes it."""
import argparse, collections, csv, fcntl, hashlib, json, os, shutil, signal, sqlite3, subprocess, sys, tempfile, threading, time
import urllib.parse
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE = "claude_code"
HSOURCE = "hermes"
HEAD = 4096          # bytes hashed at the start of a file to notice a replaced file
SEP = "\x1f"         # field separator when reading state back from duckdb
WINDOW_DAYS = 7      # hours from local midnight this many days before today are recomputed
ENV = {k: v for k, v in os.environ.items() if k != "AI_AGENT"}  # keep the duckdb output format plain

ap = argparse.ArgumentParser()
ap.add_argument("--cutoff", help="local time, ISO format; check only responses before it (no refresh)")
ap.add_argument("--refresh", action="store_true", help="refresh the hours only, store no check")
ap.add_argument("--rebuild", action="store_true", help="read every transcript again and rebuild the window")
ap.add_argument("--status", action="store_true", help="refresh once, print one line of JSON, exit")
ap.add_argument("--watch", action="store_true", help="stay running, print a line of JSON whenever it changes")
ap.add_argument("--interval", type=float, default=1.5, help="seconds between two looks in --watch (default 1.5)")
ap.add_argument("--db", default=os.path.join(HERE, "usage.duckdb"))
ap.add_argument("--root", help="Claude Code transcript folder (default: settings.json claude_code_folder, "
                               "else ~/.claude/projects)")
ap.add_argument("--hermes-db", help="Hermes state.db (default: settings.json hermes_db, else ~/.hermes/state.db)")
ap.add_argument("--settings", help="settings file (default: CLAUDE_METER_SETTINGS, else settings.json here)")
ap.add_argument("--prices", default=os.path.join(HERE, "prices.csv"), help="prices file (default prices.csv here)")
ap.add_argument("--model-names", default=os.path.join(HERE, "model_names.csv"),
                help="Hermes model names file (default model_names.csv here)")
args = ap.parse_args()
DB = os.path.abspath(args.db)
PRICES_CSV = os.path.abspath(args.prices)
SETTINGS = os.path.abspath(args.settings or os.environ.get("CLAUDE_METER_SETTINGS") or os.path.join(HERE, "settings.json"))

# ---------------------------------------------------------------- settings.json (sources, paths, duckdb)
# settings.json is shared with the plugin (look, interval). This script reads: sources {"claude_code": true/false,
# "hermes": true/false} (missing or not true/false means on), claude_code_folder, hermes_db, hermes_profiles (only
# false switches the profile databases off), claude_limits (only false switches the limits off), duckdb_path. A missing
# or broken file means the defaults; the plugin reports a broken file. Options on the command line win.
DEFAULT_ROOT, DEFAULT_HERMES_DB = "~/.claude/projects", "~/.hermes/state.db"
# ~/.duckdb/cli/latest/duckdb is where the install script of duckdb.org puts the program; it links
# ~/.local/bin/duckdb only when ~/.local/bin already exists, so on a new Linux install it may be the only place
DUCKDB_PLACES = ["~/.local/bin/duckdb", "~/.duckdb/cli/latest/duckdb", "/opt/homebrew/bin/duckdb",
                 "/usr/local/bin/duckdb"]
DUCKDB_HELP = ("duckdb program not found: install the DuckDB command line program from duckdb.org (its install "
               "script puts it at ~/.duckdb/cli/latest/duckdb) or set duckdb_path in settings.json")  # order: find_duckdb()


def load_settings():
    try:
        with open(SETTINGS) as f:
            s = json.load(f)
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError, UnicodeError):
        return {}


def find_duckdb(s):
    """-> (path of the duckdb program, None) or (None, problem). Order: duckdb_path in settings.json or
    CLAUDE_METER_DUCKDB, ~/.local/bin/duckdb, ~/.duckdb/cli/latest/duckdb, /opt/homebrew/bin/duckdb,
    /usr/local/bin/duckdb, then PATH."""
    for name, given in (("duckdb_path in " + SETTINGS, s.get("duckdb_path")),
                        ("CLAUDE_METER_DUCKDB", os.environ.get("CLAUDE_METER_DUCKDB"))):
        if isinstance(given, str) and given.strip():
            p = os.path.expanduser(given.strip())
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p, None
            return None, "%s names %s, which is not an executable file" % (name, p)
    for p in DUCKDB_PLACES:
        p = os.path.expanduser(p)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p, None
    p = shutil.which("duckdb")
    return (p, None) if p else (None, DUCKDB_HELP)


def apply_settings():
    """Set ROOT, HERMES_DB, SOURCES, DUCKDB from the command line, settings.json and the defaults."""
    global ROOT, HERMES_DB, SOURCES, DUCKDB, DUCKDB_PROBLEM, HERMES_PROFILES, LIMITS_ON
    s = load_settings()
    LIMITS_ON = s.get("claude_limits") is not False
    HERMES_PROFILES = s.get("hermes_profiles") is not False
    src = s.get("sources") if isinstance(s.get("sources"), dict) else {}
    SOURCES = {k: src.get(k) is not False for k in ("claude_code", "hermes")}
    path = lambda arg, key, default: os.path.abspath(os.path.expanduser(
        arg or (s.get(key) if isinstance(s.get(key), str) and s.get(key).strip() else default)))
    ROOT = path(args.root, "claude_code_folder", DEFAULT_ROOT)
    HERMES_DB = path(args.hermes_db, "hermes_db", DEFAULT_HERMES_DB)
    DUCKDB, DUCKDB_PROBLEM = find_duckdb(s)


def sources_state():
    """-> {"claude_code": {"on": .., "found": ..}, "hermes": {...}}; found: the folder / file exists on this computer."""
    return {"claude_code": {"on": SOURCES["claude_code"], "found": os.path.isdir(ROOT)},
            "hermes": {"on": SOURCES["hermes"], "found": os.path.isfile(HERMES_DB)}}


def hermes_dbs():
    """-> [(profile, path)]: ("", the main state.db) first, then (name, path) for every profiles/<name>/state.db
    in the folder of the main state.db, sorted by name (none when hermes_profiles is false). Only file names are
    looked at here; nothing is opened."""
    out = [("", HERMES_DB)]
    top = os.path.join(os.path.dirname(HERMES_DB), "profiles")
    if HERMES_PROFILES and os.path.isdir(top):
        try:
            names = sorted(e.name for e in os.scandir(top) if e.is_dir() and "/" not in e.name)
        except OSError:
            names = []
        main = os.path.realpath(HERMES_DB)
        for n in names:
            p = os.path.join(top, n, "state.db")
            if os.path.isfile(p) and os.path.realpath(p) != main:
                out.append((n, p))
    return out


apply_settings()
MODEL_NAMES_CSV = os.path.abspath(args.model_names)
HKEY = ["session_id", "model", "billing_provider", "billing_base_url", "billing_mode", "task"]
HCOUNT = ["api_call_count", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"]
KINDS = ["usd_input", "usd_write_5m", "usd_write_1h", "usd_cache_read", "usd_output"]
QUIET = args.status or args.watch   # stdout carries only JSON lines; notes go to stderr, the summary is left out
LOCK_WAIT = 10.0     # seconds to keep trying when another process holds usage.duckdb (a check, a refresh)
HERMES_ERROR = None  # text of the last failed read of state.db in this process, None when it was read
PROFILES_READ = []   # names of the profile databases read at the last read of Hermes
PROFILES_NOT_READ = {}   # name -> reason, profile databases that could not be read at the last read
PROFILES_NOTED = set()   # (name, reason) already noted in this process: a failing profile is named once
PROFILE_ROW = "contains(session_id, '/')"   # SQL: true for a ledger or base row from a profile database


class MeterError(Exception):
    """A refresh or check that could not be done. Plain runs exit with the text; --watch shows it and goes on."""


def note(text):
    print(text, file=sys.stderr if QUIET else sys.stdout)

# The week runs Friday 06:00 to the next Friday 06:00, local wall clock time (hours.hour is local time).
# DuckDB weeks start on Monday; Friday 06:00 is 4 days and 6 hours later. "Now" is localtimestamp: the local
# wall clock time (time zone from the system, through the ICU extension built into the duckdb program).
# Dollars of a model missing from prices.csv are NULL in hours; the sums leave them out and unpriced_models
# counts them. The views read the table prices (counted), so the table prices must exist before them. hours_left is real elapsed hours (167 or 169 in a week with a clock change).
VIEWS_BODY = """
CREATE TABLE IF NOT EXISTS week_notes(week_start TIMESTAMP, note VARCHAR);
-- sources switched off in settings.json (sources): one row per source with counted false; a refresh rewrites this
-- table when the settings change. Like the counted flag of prices, it is applied when the views are read: hours
-- keeps the rows of a switched off source, hours_flagged leaves them out, so every total below leaves them out
-- and they come back, without a rebuild, when the source is switched on again. A source without a row is on.
CREATE TABLE IF NOT EXISTS source_switches(source VARCHAR, counted BOOLEAN);
CREATE OR REPLACE MACRO week_start_of(t) AS
  date_trunc('week', t::TIMESTAMP - INTERVAL '4 days 6 hours') + INTERVAL '4 days 6 hours';
-- counted: from the price row whose price_key equals hours.model. For Claude Code hours.model is the model name
-- and the price key is that name or name || ':over100k' (one hours row can hold both); the flag of the base name
-- is used, and prices.csv must give both the same value (checked when it is read). For Hermes hours.model is
-- already the price key from model_names.csv (or the Hermes name when it has no mapping). A model without a
-- price row has no flag: it is counted (and its total is incomplete). counted_flag reads the column as text,
-- so it also works on a prices table an older version made with SELECT * (yes / no detected as BOOLEAN).
CREATE OR REPLACE MACRO counted_flag(c) AS coalesce(lower(trim(c::VARCHAR)) NOT IN ('no', 'false'), true);
CREATE OR REPLACE VIEW hours_flagged AS
  SELECT h.*, coalesce(p.counted, true) AS counted
  FROM hours h LEFT JOIN (SELECT price_key, bool_and(counted_flag(counted)) AS counted FROM prices GROUP BY price_key) p
    ON p.price_key = h.model
  WHERE h.source NOT IN (SELECT source FROM source_switches WHERE NOT counted);
CREATE OR REPLACE VIEW weeks_by_model AS
  SELECT week_start_of(hour) AS week_start, week_start_of(hour) + INTERVAL 7 DAY AS week_end,
    source, side, model, sum(responses)::BIGINT AS responses, sum(input_tokens)::BIGINT AS input_tokens,
    sum(cache_write_5m_tokens)::BIGINT AS cache_write_5m_tokens,
    sum(cache_write_1h_tokens)::BIGINT AS cache_write_1h_tokens,
    sum(cache_read_tokens)::BIGINT AS cache_read_tokens, sum(output_tokens)::BIGINT AS output_tokens,
    sum(usd_input) AS usd_input, sum(usd_cache_write) AS usd_cache_write, sum(usd_cache_read) AS usd_cache_read,
    sum(usd_output) AS usd_output, sum(usd) AS usd, coalesce(bool_or(approximate), false) AS approximate, counted
  FROM hours_flagged GROUP BY ALL;
CREATE OR REPLACE VIEW weeks AS
  WITH w AS (SELECT week_start_of(hour) AS week_start, * FROM hours_flagged)
  SELECT week_start, week_start + INTERVAL 7 DAY AS week_end,
    CASE WHEN localtimestamp >= week_start AND localtimestamp < week_start + INTERVAL 7 DAY THEN 'running'
         WHEN week_start IN (SELECT week_start FROM week_notes) THEN 'incomplete'
         ELSE 'complete' END AS state,
    coalesce(sum(responses) FILTER (WHERE counted), 0)::BIGINT AS responses,
    coalesce(sum(input_tokens) FILTER (WHERE counted), 0)::BIGINT AS input_tokens,
    coalesce(sum(cache_write_5m_tokens) FILTER (WHERE counted), 0)::BIGINT AS cache_write_5m_tokens,
    coalesce(sum(cache_write_1h_tokens) FILTER (WHERE counted), 0)::BIGINT AS cache_write_1h_tokens,
    coalesce(sum(cache_read_tokens) FILTER (WHERE counted), 0)::BIGINT AS cache_read_tokens,
    coalesce(sum(output_tokens) FILTER (WHERE counted), 0)::BIGINT AS output_tokens,
    round(coalesce(sum(usd) FILTER (WHERE counted), 0), 2) AS usd,
    round(coalesce(sum(usd) FILTER (WHERE counted AND source = 'claude_code'), 0), 2) AS usd_claude_code,
    round(coalesce(sum(usd) FILTER (WHERE counted AND source = 'hermes'), 0), 2) AS usd_hermes,
    round(coalesce(sum(usd) FILTER (WHERE counted AND side = 'main'), 0), 2) AS usd_main,
    round(coalesce(sum(usd) FILTER (WHERE counted AND side = 'subagent'), 0), 2) AS usd_subagents,
    round(coalesce(sum(usd_cache_write) FILTER (WHERE counted), 0), 2) AS usd_cache_write,
    round(coalesce(sum(usd_cache_read) FILTER (WHERE counted), 0), 2) AS usd_cache_read,
    round(coalesce(sum(usd_output) FILTER (WHERE counted), 0), 2) AS usd_output,
    round(coalesce(sum(usd_input) FILTER (WHERE counted), 0), 2) AS usd_input,
    count(DISTINCT model) FILTER (WHERE counted AND usd IS NULL) AS unpriced_models,
    coalesce(bool_or(approximate) FILTER (WHERE counted), false) AS approximate,
    round(coalesce(sum(usd) FILTER (WHERE NOT counted), 0), 2) AS usd_not_counted
  FROM w GROUP BY week_start ORDER BY week_start;
CREATE OR REPLACE VIEW current_week AS
  WITH n AS (SELECT localtimestamp AS now, week_start_of(localtimestamp) AS week_start)
  SELECT n.week_start, n.week_start + INTERVAL 7 DAY AS week_end,
    (epoch((n.week_start + INTERVAL 7 DAY)::TIMESTAMPTZ) - epoch(n.now::TIMESTAMPTZ)) / 3600 AS hours_left,
    coalesce(sum(h.usd) FILTER (WHERE h.counted), 0) AS usd,
    coalesce(sum(h.usd) FILTER (WHERE h.counted AND h.hour >= n.now::DATE), 0) AS usd_today,
    coalesce(sum(h.usd) FILTER (WHERE h.counted AND h.source = 'claude_code'), 0) AS usd_claude_code,
    coalesce(sum(h.usd) FILTER (WHERE h.counted AND h.source = 'hermes'), 0) AS usd_hermes,
    coalesce(sum(h.usd) FILTER (WHERE h.counted AND h.side = 'main'), 0) AS usd_main,
    coalesce(sum(h.usd) FILTER (WHERE h.counted AND h.side = 'subagent'), 0) AS usd_subagents,
    coalesce(sum(h.usd_input) FILTER (WHERE h.counted), 0) AS usd_input,
    coalesce(sum(h.usd_cache_write) FILTER (WHERE h.counted), 0) AS usd_cache_write,
    coalesce(sum(h.usd_cache_read) FILTER (WHERE h.counted), 0) AS usd_cache_read,
    coalesce(sum(h.usd_output) FILTER (WHERE h.counted), 0) AS usd_output,
    coalesce(sum(h.responses) FILTER (WHERE h.counted), 0)::BIGINT AS responses,
    count(DISTINCT h.model) FILTER (WHERE h.counted AND h.model IS NOT NULL AND h.usd IS NULL) AS unpriced_models,
    coalesce(bool_or(h.approximate) FILTER (WHERE h.counted), false) AS approximate, max(h.hour) AS last_hour,
    coalesce(sum(h.usd) FILTER (WHERE NOT h.counted), 0) AS usd_not_counted,
    coalesce(sum(h.responses) FILTER (WHERE NOT h.counted), 0)::BIGINT AS responses_not_counted
  FROM n LEFT JOIN hours_flagged h ON h.hour >= n.week_start AND h.hour < n.week_start + INTERVAL 7 DAY
  GROUP BY n.week_start, n.now;
CREATE OR REPLACE VIEW current_week_by_model AS
  SELECT m.* FROM weeks_by_model m JOIN current_week c ON m.week_start = c.week_start
  ORDER BY m.usd DESC NULLS LAST, m.source, m.side, m.model;
"""
# the views carry a tag of their text, so a changed definition is put in place on the next refresh
VIEWS_TAG = "views " + hashlib.md5(VIEWS_BODY.encode()).hexdigest()[:12]
VIEWS = VIEWS_BODY + f"COMMENT ON VIEW current_week IS '{VIEWS_TAG}';\n"

HOURS_SCHEMA = """
CREATE TABLE IF NOT EXISTS hours(source VARCHAR, hour TIMESTAMP, side VARCHAR, model VARCHAR, responses BIGINT,
  input_tokens BIGINT, cache_write_5m_tokens BIGINT, cache_write_1h_tokens BIGINT, cache_read_tokens BIGINT,
  output_tokens BIGINT, usd_input DOUBLE, usd_cache_write DOUBLE, usd_cache_read DOUBLE, usd_output DOUBLE, usd DOUBLE,
  approximate BOOLEAN DEFAULT false);
ALTER TABLE hours ADD COLUMN IF NOT EXISTS approximate BOOLEAN DEFAULT false;
CREATE TABLE IF NOT EXISTS hermes_sessions(session_id VARCHAR, model VARCHAR, billing_provider VARCHAR,
  billing_base_url VARCHAR, billing_mode VARCHAR, task VARCHAR, side VARCHAR, api_call_count BIGINT,
  input_tokens BIGINT, output_tokens BIGINT, cache_read_tokens BIGINT, cache_write_tokens BIGINT,
  first_seen TIMESTAMP, last_seen TIMESTAMP, seen_at TIMESTAMP);
CREATE TABLE IF NOT EXISTS hermes_increases(session_id VARCHAR, model VARCHAR, billing_provider VARCHAR,
  billing_base_url VARCHAR, billing_mode VARCHAR, task VARCHAR, side VARCHAR, hour TIMESTAMP,
  stretch_from TIMESTAMP, last_seen TIMESTAMP, api_call_count BIGINT, input_tokens BIGINT, output_tokens BIGINT,
  cache_read_tokens BIGINT, cache_write_tokens BIGINT, approximate BOOLEAN, recorded_at TIMESTAMP);
CREATE TABLE IF NOT EXISTS seen_responses(source VARCHAR, message_id VARCHAR, ts TIMESTAMP, hour TIMESTAMP,
  side VARCHAR, model VARCHAR, price_key VARCHAR, input_tokens BIGINT, cache_write_5m_tokens BIGINT,
  cache_write_1h_tokens BIGINT, cache_read_tokens BIGINT, output_tokens BIGINT);
CREATE TABLE IF NOT EXISTS transcript_files(path VARCHAR, inode BIGINT, size BIGINT, mtime_ns BIGINT,
  bytes_read BIGINT, head_len INTEGER, head_sha1 VARCHAR, read_at TIMESTAMP);
"""

# checks and check_rows. Step 4 added the columns from week_start on (checks) and source, week_start
# (check_rows). The rows stored before step 4 are filled once (they are the rows with source NULL): they
# were Claude Code only; a check's week is the week of its last counted moment (cutoff_at - 1 microsecond);
# an old check_rows row covers a whole day, so on a Friday (the day holding the 06:00 week boundary) its
# week_start stays NULL. Their usd_week_* stay NULL: their rows start at window_first_day, after the start
# of their week, so the week cannot be summed from them without recounting. Inline expression instead of
# the macro week_start_of, so this runs before the views exist.
CHECKS_SCHEMA = """
CREATE TABLE IF NOT EXISTS checks(check_id INTEGER PRIMARY KEY, checked_at TIMESTAMP, cutoff_at TIMESTAMP,
  window_first_day DATE, window_last_day DATE, files_read INTEGER, unparsed_lines INTEGER, responses INTEGER,
  usd_window DOUBLE, usd_cutoff_day DOUBLE, prices_read_on DATE, week_start TIMESTAMP, source VARCHAR,
  usd_week_claude_code DOUBLE, usd_week_hermes DOUBLE, usd_week DOUBLE, agrees_with_hours BOOLEAN);
ALTER TABLE checks ADD COLUMN IF NOT EXISTS week_start TIMESTAMP;
ALTER TABLE checks ADD COLUMN IF NOT EXISTS source VARCHAR;
ALTER TABLE checks ADD COLUMN IF NOT EXISTS usd_week_claude_code DOUBLE;
ALTER TABLE checks ADD COLUMN IF NOT EXISTS usd_week_hermes DOUBLE;
ALTER TABLE checks ADD COLUMN IF NOT EXISTS usd_week DOUBLE;
ALTER TABLE checks ADD COLUMN IF NOT EXISTS agrees_with_hours BOOLEAN;
CREATE TABLE IF NOT EXISTS check_rows(check_id INTEGER, day DATE, side VARCHAR, model VARCHAR, responses BIGINT,
  input_tokens BIGINT, cache_write_5m_tokens BIGINT, cache_write_1h_tokens BIGINT, cache_read_tokens BIGINT,
  output_tokens BIGINT, usd_input DOUBLE, usd_cache_write DOUBLE, usd_cache_read DOUBLE, usd_output DOUBLE, usd DOUBLE,
  source VARCHAR, week_start TIMESTAMP);
ALTER TABLE check_rows ADD COLUMN IF NOT EXISTS source VARCHAR;
ALTER TABLE check_rows ADD COLUMN IF NOT EXISTS week_start TIMESTAMP;
UPDATE checks SET source = 'claude_code', week_start = date_trunc('week', cutoff_at - INTERVAL 1 MICROSECOND
    - INTERVAL '4 days 6 hours') + INTERVAL '4 days 6 hours'
  WHERE source IS NULL;
UPDATE check_rows SET source = 'claude_code', week_start = CASE WHEN dayofweek(day) = 5 THEN NULL
    ELSE date_trunc('week', day::TIMESTAMP - INTERVAL '4 days 6 hours') + INTERVAL '4 days 6 hours' END
  WHERE source IS NULL;
"""
CHECK_COLS = ("checks.agrees_with_hours", "check_rows.week_start")  # present once CHECKS_SCHEMA has run

DAYS_VIEW = """
CREATE OR REPLACE VIEW days AS
  SELECT source, hour::DATE AS day, side, model, sum(responses)::BIGINT AS responses,
    sum(input_tokens)::BIGINT AS input_tokens, sum(cache_write_5m_tokens)::BIGINT AS cache_write_5m_tokens,
    sum(cache_write_1h_tokens)::BIGINT AS cache_write_1h_tokens, sum(cache_read_tokens)::BIGINT AS cache_read_tokens,
    sum(output_tokens)::BIGINT AS output_tokens, sum(usd_input) AS usd_input, sum(usd_cache_write) AS usd_cache_write,
    sum(usd_cache_read) AS usd_cache_read, sum(usd_output) AS usd_output, sum(usd) AS usd
  FROM hours GROUP BY ALL;
"""


DUCK_STARTS = [0]   # how many times this process started the duckdb program


def duck(sql, readonly=False, extra=()):
    """Run sql in the duckdb program. When another process holds the database (duckdb lets one writing process at
    a time, and no reader next to a writer), the program fails at opening, before any statement ran; try again
    for up to LOCK_WAIT seconds."""
    if DUCKDB is None:
        raise MeterError(DUCKDB_PROBLEM)
    cmd = [DUCKDB] + (["-readonly"] if readonly else []) + list(extra) + [DB]
    end = time.time() + LOCK_WAIT
    while True:
        DUCK_STARTS[0] += 1
        r = subprocess.run(cmd, input=".bail on\n" + sql, text=True, capture_output=True, env=ENV)
        if r.returncode == 0 or "Could not set lock on file" not in r.stderr or time.time() > end:
            return r
        time.sleep(0.2)


def q(s):
    return "NULL" if s is None else "'" + str(s).replace("'", "''") + "'"


def parse_usage(d):
    """One json-parsed transcript line -> (message id, local time, model, [5 token counts]) or None."""
    m = d.get("message") if isinstance(d, dict) else None
    if d.get("type") != "assistant" or not isinstance(m, dict) or not m.get("usage") or not m.get("id"):
        return None
    ts = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).astimezone()
    u = m["usage"]
    cc = u.get("cache_creation") or {}
    w5, w1 = cc.get("ephemeral_5m_input_tokens", 0), cc.get("ephemeral_1h_input_tokens", 0)
    if not cc:  # no split recorded: treat the whole cache write as 5 minute
        w5 = u.get("cache_creation_input_tokens", 0)
    return m["id"], ts, m.get("model"), [u.get("input_tokens", 0), w5, w1,
                                         u.get("cache_read_input_tokens", 0), u.get("output_tokens", 0)]


PRICE_COLS = ["price_key", "usd_input", "usd_write_5m", "usd_write_1h", "usd_cache_read", "usd_output"]


def counted_value(v):
    """The counted cell of prices.csv -> True / False, or None when it is not yes / no / empty."""
    v = (v or "").strip().lower()
    return True if v in ("", "yes") else False if v == "no" else None


def load_prices():
    """Read and check prices.csv before anything is written. -> (price rows by price_key, True when the file has
    the column counted, md5 of prices.csv and model_names.csv). Stops (MeterError) on a counted value other than
    yes / no / empty, and when a key 'NAME:SUFFIX' (claude-haiku-5-5:over100k) has another counted value than
    NAME: one hours row holds both, so they must agree."""
    try:
        with open(PRICES_CSV, "rb") as f:
            raw = f.read()
        with open(MODEL_NAMES_CSV, "rb") as f:
            raw_names = f.read()
    except OSError as e:
        raise MeterError("could not read %s: %s; nothing changed" % (e.filename, e.strerror))
    sig = hashlib.md5(raw + b"\0" + raw_names).hexdigest()
    rd = csv.DictReader(raw.decode("utf-8", errors="replace").splitlines())
    head = rd.fieldnames or []
    missing = [c for c in PRICE_COLS + ["read_on"] if c not in head]
    if missing:
        raise MeterError("%s: column %s missing; nothing changed" % (PRICES_CSV, ", ".join(missing)))
    prices = {}
    for n, r in enumerate(rd, start=2):
        c = counted_value(r.get("counted"))
        if c is None:
            raise MeterError("%s line %d (%s): counted must be yes or no (empty means yes), not %r; nothing changed"
                             % (PRICES_CSV, n, r["price_key"], r["counted"]))
        r["counted_flag"] = c
        prices[r["price_key"]] = r
    for k, r in prices.items():
        base = k.split(":")[0]
        if base != k and base in prices and prices[base]["counted_flag"] != r["counted_flag"]:
            raise MeterError("%s: %s and %s must have the same counted value (one hours row holds both); "
                             "nothing changed" % (PRICES_CSV, base, k))
    return prices, set(head), sig


def prices_sql(cols, sig, mark=True):
    """SQL that puts prices.csv in the table prices (all columns read as text, then cast), with the column counted
    as BOOLEAN after usd_output, and (mark) the md5 of the two files as the table's comment. A check does not mark:
    it does not recompute hours, so the next refresh must still see the files as new."""
    flag = ("CASE WHEN counted IS NULL OR lower(trim(counted)) IN ('', 'yes') THEN true "
            "WHEN lower(trim(counted)) = 'no' THEN false "
            "ELSE error('prices.csv: counted must be yes or no, not ' || counted) END" if "counted" in cols else "true")
    return ("CREATE OR REPLACE TABLE prices AS SELECT price_key, usd_input::DOUBLE AS usd_input, "
            "usd_write_5m::DOUBLE AS usd_write_5m, usd_write_1h::DOUBLE AS usd_write_1h, "
            "usd_cache_read::DOUBLE AS usd_cache_read, usd_output::DOUBLE AS usd_output, %s AS counted, "
            "read_on::DATE AS read_on, %s AS source FROM read_csv(%s, header=true, all_varchar=true);\n"
            "%s" % (flag, "source" if "source" in cols else "NULL::VARCHAR", q(PRICES_CSV),
                    "COMMENT ON TABLE prices IS %s;\n" % q("files " + sig) if mark else ""))


def price_key(model, t):
    if model == "claude-haiku-5-5" and sum(t[:4]) > 100000:
        return model + ":over100k"
    return model


# ---------------------------------------------------------------- refresh (hours)

HSUM = "SELECT md5(coalesce(string_agg(h::VARCHAR, '|' ORDER BY h::VARCHAR), '')) FROM hermes_sessions h"


def read_state():
    """-> (file state by path, set of (table name, table type), Hermes state by key, checksum of hermes_sessions),
    read from the database in read-only mode."""
    empty_sum = hashlib.md5(b"").hexdigest()
    if not os.path.exists(DB):
        return {}, set(), {}, empty_sum
    r = duck("SELECT 'T', table_name, table_type FROM information_schema.tables WHERE table_schema = 'main';\n"
             "SELECT 'T', table_name || '.' || column_name, 'COLUMN' FROM information_schema.columns "
             "WHERE table_schema = 'main' AND table_name || '.' || column_name IN "
             "('hours.approximate', '" + "', '".join(CHECK_COLS) + "');\n"
             "SELECT 'T', 'views', comment FROM duckdb_views() WHERE schema_name = 'main' "
             "AND view_name = 'current_week';\n"
             "SELECT 'T', 'prices', comment FROM duckdb_tables() WHERE schema_name = 'main' "
             "AND table_name = 'prices';\n",
             readonly=True, extra=["-list", "-noheader", "-separator", SEP])
    if r.returncode:
        raise MeterError("could not read " + DB + ": " + r.stderr.strip())
    tables = {tuple(l.split(SEP)[1:3]) for l in r.stdout.splitlines() if l.startswith("T" + SEP)}
    state, hstate, hsum = {}, {}, empty_sum
    sql = ""
    if ("transcript_files", "BASE TABLE") in tables:
        sql += "SELECT 'F', path, inode, size, mtime_ns, bytes_read, head_len, head_sha1 FROM transcript_files;\n"
    if ("hermes_sessions", "BASE TABLE") in tables:
        sql += ("SELECT 'H', %s, %s, strftime(seen_at, '%%Y-%%m-%%d %%H:%%M:%%S.%%f') FROM hermes_sessions;\n"
                % (", ".join(HKEY), ", ".join(HCOUNT)))
        sql += "SELECT 'M', (%s);\n" % HSUM
    if ("source_switches", "BASE TABLE") in tables:
        sql += "SELECT 'S', source, counted FROM source_switches WHERE NOT counted ORDER BY source;\n"
    if sql:
        r = duck(sql, readonly=True, extra=["-list", "-noheader", "-separator", SEP])
        if r.returncode:
            raise MeterError("could not read " + DB + ": " + r.stderr.strip())
        for l in r.stdout.splitlines():
            f = l.split(SEP)
            if f[0] == "F" and len(f) == 8:
                state[f[1]] = dict(inode=int(f[2]), size=int(f[3]), mtime_ns=int(f[4]), bytes_read=int(f[5]),
                                   head_len=int(f[6]), head_sha1=f[7])
            elif f[0] == "H" and len(f) == 13:
                hstate[tuple(f[1:7])] = dict(c=[int(x) for x in f[7:12]],
                                             seen_at=datetime.strptime(f[12], "%Y-%m-%d %H:%M:%S.%f").timestamp())
            elif f[0] == "M" and len(f) == 2:
                hsum = f[1]
            elif f[0] == "S" and len(f) == 3:
                tables.add(("off", f[1]))       # a source switched off in the database
    return state, tables, hstate, hsum


HERMES_SQL = ("SELECT u.session_id, u.model, u.billing_provider, u.billing_base_url, u.billing_mode, u.task, "
              "s.source, u.api_call_count, u.input_tokens, u.output_tokens, u.cache_read_tokens, "
              "u.cache_write_tokens, u.first_seen, u.last_seen "
              "FROM session_model_usage u LEFT JOIN sessions s ON s.id = u.session_id")


def read_one(path):
    """-> rows of session_model_usage with the session's source from one state.db, opened read-only. Raises
    sqlite3.Error when it cannot be read."""
    # same text as urllib.request.pathname2url on macOS and Linux (quote with "/" kept), without importing
    # urllib.request, which can open network connections; this script opens none
    con = sqlite3.connect("file:" + urllib.parse.quote(path) + "?mode=ro", uri=True)
    try:
        return con.execute(HERMES_SQL).fetchall()
    finally:
        con.close()


def read_hermes():
    """-> (unix time just before the read, rows of session_model_usage with the session's source), or (None, [])
    when the main state.db cannot be opened and no profile database was read. Every database is opened read-only;
    only sessions and session_model_usage are read. A profile row's session id becomes "<profile>/<session id>".
    A profile database that cannot be read is skipped (PROFILES_NOT_READ) and noted once per process."""
    global HERMES_ERROR, PROFILES_READ, PROFILES_NOT_READ
    t_read = time.time()
    HERMES_ERROR, PROFILES_READ, PROFILES_NOT_READ = None, [], {}
    rows, main_ok = [], True
    for prof, path in hermes_dbs():
        if not os.path.isfile(path):
            continue             # not installed (main) or gone since it was listed (profile): nothing to count
        try:
            got = read_one(path)
        except sqlite3.Error as e:
            if not prof:
                HERMES_ERROR = "could not read " + path + " (" + str(e) + ")"
                note("hermes: " + HERMES_ERROR + "; Hermes skipped this time")
                main_ok = False
            else:
                PROFILES_NOT_READ[prof] = str(e)
                if QUIET and (prof, str(e)) not in PROFILES_NOTED:   # plain runs name it in their summary line
                    PROFILES_NOTED.add((prof, str(e)))
                    note("hermes: could not read the database of profile %s, %s (%s); that profile is skipped "
                         "until it can be read (said once)" % (prof, path, e))
            continue
        if prof:
            PROFILES_READ.append(prof)
            got = [(prof + "/" + str(r[0]),) + tuple(r[1:]) for r in got]
        rows += got
    if not main_ok and not PROFILES_READ:
        return None, []
    return t_read, rows


def ts_sql(x):
    return datetime.fromtimestamp(x).strftime("%Y-%m-%d %H:%M:%S.%f")


def hermes_changes(rows, hstate, t_read, start):
    """Compare state.db with the last counters seen. -> (new base rows, ledger rows, notes, stats)."""
    base, incs, notes = [], [], []
    st = collections.Counter(rows=len(rows))
    hour_of = lambda x: datetime.fromtimestamp(x).replace(minute=0, second=0, microsecond=0)
    for r in rows:
        key = tuple("" if v is None else str(v) for v in r[:6])
        side = "subagent" if r[6] == "subagent" else "main"
        c = [int(v or 0) for v in r[7:12]]
        fs, ls = r[12], r[13]
        ls = ls if ls is not None else (fs if fs is not None else t_read)
        fs = fs if fs is not None else ls
        prev = hstate.get(key)
        if prev and prev["c"] == c:
            continue
        base.append((key, side, c, fs, ls))
        if prev is None:
            if ls < start.timestamp():
                st["old"] += 1   # history before the window: counters stored, nothing booked
                continue
            d, frm = c, fs
        elif any(a < b for a, b in zip(c, prev["c"])):
            st["down"] += 1
            notes.append("hermes: counters went down for session %s, model %s%s: nothing booked, new base stored"
                         % (key[0], key[1], ", task " + key[5] if key[5] else ""))
            continue
        else:
            d, frm = [a - b for a, b in zip(c, prev["c"])], max(prev["seen_at"], fs)
        hour = hour_of(ls)
        approx = hour_of(frm) != hour
        st["booked"] += 1
        st["approx"] += approx
        incs.append((key, side, hour, frm, ls, d, approx))
    return base, incs, notes, st


def refresh(rebuild=False):
    t0 = time.time()
    _, pcols, psig = load_prices()   # stops here, before anything is written, on a bad prices.csv
    now = datetime.now().astimezone()
    start = datetime.combine(now.date() - timedelta(days=WINDOW_DAYS), datetime.min.time()).astimezone()
    start_s = start.strftime("%Y-%m-%d %H:%M:%S")
    state, tables, hstate, hsum = read_state()
    if rebuild:
        state = {}
    paths = []
    for d, _, names in (os.walk(ROOT) if SOURCES["claude_code"] else ()):   # switched off: not read at all
        for n in names:
            if n.endswith(".jsonl"):
                paths.append(os.path.join(d, n))
    paths.sort()
    on_disk = set(paths)
    gone = [p for p in state if p.startswith(ROOT + os.sep) and p not in on_disk] if SOURCES["claude_code"] else []
    new_state, cand = [], {}
    stats = collections.Counter()
    for p in paths:
        try:
            st = os.stat(p)
        except FileNotFoundError:
            continue
        if st.st_mtime < start.timestamp():
            continue  # last written before the window: holds nothing the window needs
        stats["files"] += 1
        prev = state.get(p)
        if prev and prev["inode"] == st.st_ino and prev["size"] == st.st_size and prev["mtime_ns"] == st.st_mtime_ns:
            continue  # unchanged since the last refresh
        with open(p, "rb") as f:
            pos = 0
            if prev and prev["inode"] == st.st_ino and st.st_size >= prev["bytes_read"]:
                if hashlib.sha1(f.read(prev["head_len"])).hexdigest() == prev["head_sha1"]:
                    pos = prev["bytes_read"]
            if prev and pos == 0 and prev["bytes_read"] > 0:
                stats["reread"] += 1  # shrank or replaced: read again from the start
            f.seek(pos)
            data = f.read()
            end = data.rfind(b"\n") + 1      # only complete lines; a last line without newline waits
            bytes_read = pos + end
            head_len = min(bytes_read, HEAD)
            f.seek(0)
            head_sha1 = hashlib.sha1(f.read(head_len)).hexdigest()
        stats["changed"] += 1
        side = "subagent" if "/subagents/" in p else "main"
        for raw in data[:end].split(b"\n"):
            if not raw:
                continue
            stats["lines"] += 1
            if b'"usage"' not in raw:
                continue  # cannot hold a response with usage; skip the json parse
            try:
                r = parse_usage(json.loads(raw.decode("utf-8", errors="replace")))
            except Exception:
                stats["bad"] += 1
                continue
            if r is None:
                continue
            mid, ts, model, t = r
            if mid not in cand or t[4] > cand[mid][3][4]:
                cand[mid] = (ts, side, model, t)
        new_state.append((p, st.st_ino, pos + len(data), st.st_mtime_ns, bytes_read, head_len, head_sha1))

    global HERMES_ERROR
    if SOURCES["hermes"]:
        t_read, hrows = read_hermes()
    else:
        t_read, hrows, HERMES_ERROR = None, [], None                         # switched off: not read at all
    hbase, hincs, hnotes, hst = hermes_changes(hrows, hstate, t_read, start) if t_read else ([], [], [], collections.Counter())

    # switched off sources, and "hermes_profiles" when the profile databases are switched off (a row in
    # source_switches that matches no source in hours, so hours_flagged is not affected by it)
    off = sorted([k for k, v in SOURCES.items() if not v] + ([] if HERMES_PROFILES else ["hermes_profiles"]))
    was_off = {t[1] for t in tables if t[0] == "off"}
    switches_changed = was_off != set(off)
    profiles_switched = ("hermes_profiles" in was_off) != (not HERMES_PROFILES) and ("hermes_increases", "BASE TABLE") in tables
    needs_schema = not {("hours", "BASE TABLE"), ("days", "VIEW"), ("hours.approximate", "COLUMN"),
                        ("hermes_sessions", "BASE TABLE"), ("hermes_increases", "BASE TABLE"),
                        ("week_notes", "BASE TABLE"), ("source_switches", "BASE TABLE"), ("views", VIEWS_TAG),
                        ("prices", "files " + psig)} <= tables or switches_changed
    # checks and check_rows only get their columns (and the old rows filled once) when the columns are missing;
    # otherwise a refresh does not touch them at all
    needs_checks = not {(c, "COLUMN") for c in CHECK_COLS} <= tables
    needs_schema = needs_schema or needs_checks
    if not (new_state or gone or rebuild or needs_schema or hbase):
        if not QUIET:
            print(f"refresh: nothing new ({stats['files']} files, {hst['rows']} Hermes rows checked) "
                  f"in {time.time() - t0:.2f} s")
            print(profiles_text())
        return

    rows = []
    for mid, (ts, side, model, t) in cand.items():
        if ts < start:
            continue  # before the window: those hours are frozen
        hour = ts.replace(minute=0, second=0, microsecond=0)
        rows.append("(%s,%s,TIMESTAMP '%s',TIMESTAMP '%s',%s,%s,%s,%d,%d,%d,%d,%d)" % (
            q(SOURCE), q(mid), ts.strftime("%Y-%m-%d %H:%M:%S.%f"), hour.strftime("%Y-%m-%d %H:%M:%S"),
            q(side), q(model), q(price_key(model, t)), *t))
    files_sql = ",\n".join("(%s,%d,%d,%d,%d,%d,%s,TIMESTAMP '%s')" % (q(p), ino, size, mt, br, hl, q(h),
                           now.strftime("%Y-%m-%d %H:%M:%S")) for p, ino, size, mt, br, hl, h in new_state)
    touched = [s[0] for s in new_state] + gone
    W = f"source = '{SOURCE}' AND hour >= TIMESTAMP '{start_s}'"
    now_s = now.strftime("%Y-%m-%d %H:%M:%S.%f")
    hbase_sql = ",\n".join("(%s,%s,%s,TIMESTAMP '%s',TIMESTAMP '%s',TIMESTAMP '%s')" % (
        ",".join(q(k) for k in key), q(side), ",".join(str(x) for x in c), ts_sql(fs), ts_sql(ls), ts_sql(t_read))
        for key, side, c, fs, ls in hbase)
    hinc_sql = ",\n".join("(%s,%s,TIMESTAMP '%s',TIMESTAMP '%s',TIMESTAMP '%s',%s,%s,TIMESTAMP '%s')" % (
        ",".join(q(k) for k in key), q(side), hour.strftime("%Y-%m-%d %H:%M:%S"), ts_sql(frm), ts_sql(ls),
        ",".join(str(x) for x in d), "true" if approx else "false", now_s)
        for key, side, hour, frm, ls, d, approx in hincs)
    keyeq = " AND ".join(f"s.{k} = b.{k}" for k in HKEY)
    # Hermes hours recomputed from the ledger: the window, hours that got a new ledger row and, when the profile
    # switch changed, every hour that holds a profile row; profile rows are left out while profiles are off
    HW = (f"(hour >= TIMESTAMP '{start_s}' OR hour IN (SELECT h_inc.hour FROM h_inc)"
          + (f" OR hour IN (SELECT hour FROM hermes_increases WHERE {PROFILE_ROW})" if profiles_switched else "") + ")")
    HP = "true" if HERMES_PROFILES else f"NOT {PROFILE_ROW.replace('session_id', 'i.session_id')}"
    sql = f"""
BEGIN;
{HOURS_SCHEMA}
{CHECKS_SCHEMA if needs_checks else ""}
{"DROP TABLE days;" if ("days", "BASE TABLE") in tables else ""}
{DAYS_VIEW}
{prices_sql(pcols, psig)}
{VIEWS}
DELETE FROM source_switches;
{"INSERT INTO source_switches VALUES " + ", ".join("(%s, false)" % q(s) for s in off) + ";" if off else ""}
-- the first refresh of a new database notes when counting started on this install (the window's start: nothing
-- before it is read), and so marks the week holding that moment as incomplete; a database with a note keeps it
INSERT INTO week_notes SELECT week_start_of(TIMESTAMP '{start_s}'), 'counting on this install started at {start_s} local time; usage before it is not counted'
  WHERE NOT EXISTS (SELECT 1 FROM week_notes);
SELECT CASE WHEN ({HSUM}) <> {q(hsum)} THEN error('hermes_sessions changed since it was read; run again') END;
{"DELETE FROM transcript_files; DELETE FROM seen_responses WHERE source = '" + SOURCE + "';" if rebuild else ""}
CREATE TEMP TABLE cand AS SELECT * FROM seen_responses LIMIT 0;
{"INSERT INTO cand VALUES " + ",".join(rows) + ";" if rows else ""}
DELETE FROM seen_responses s USING cand c
  WHERE s.source = c.source AND s.message_id = c.message_id AND c.output_tokens > s.output_tokens;
INSERT INTO seen_responses SELECT c.* FROM cand c WHERE NOT EXISTS
  (SELECT 1 FROM seen_responses s WHERE s.source = c.source AND s.message_id = c.message_id);
DELETE FROM seen_responses WHERE source = '{SOURCE}' AND hour < TIMESTAMP '{start_s}';
DELETE FROM hours WHERE {W};
INSERT INTO hours
  WITH k AS (SELECT hour, side, model, price_key, count(*) AS n, sum(input_tokens) AS i,
      sum(cache_write_5m_tokens) AS w5, sum(cache_write_1h_tokens) AS w1, sum(cache_read_tokens) AS cr,
      sum(output_tokens) AS o
    FROM seen_responses WHERE {W} GROUP BY ALL),
  p AS (SELECT k.*, p.price_key IS NOT NULL AS priced, i * p.usd_input / 1e6 AS d_in,
      (w5 * p.usd_write_5m + w1 * p.usd_write_1h) / 1e6 AS d_cw, cr * p.usd_cache_read / 1e6 AS d_cr,
      o * p.usd_output / 1e6 AS d_out
    FROM k LEFT JOIN prices p ON p.price_key = k.price_key)
  SELECT '{SOURCE}', hour, side, model, sum(n), sum(i), sum(w5), sum(w1), sum(cr), sum(o),
    CASE WHEN bool_and(priced) THEN sum(d_in) END, CASE WHEN bool_and(priced) THEN sum(d_cw) END,
    CASE WHEN bool_and(priced) THEN sum(d_cr) END, CASE WHEN bool_and(priced) THEN sum(d_out) END,
    CASE WHEN bool_and(priced) THEN sum(d_in) + sum(d_cw) + sum(d_cr) + sum(d_out) END, false
  FROM p GROUP BY hour, side, model;
CREATE TEMP TABLE model_names AS SELECT * FROM read_csv({q(MODEL_NAMES_CSV)}, header=true, all_varchar=true);
CREATE TEMP TABLE h_base AS SELECT * FROM hermes_sessions LIMIT 0;
{"INSERT INTO h_base VALUES " + hbase_sql + ";" if hbase_sql else ""}
DELETE FROM hermes_sessions s USING h_base b WHERE {keyeq};
INSERT INTO hermes_sessions SELECT * FROM h_base;
CREATE TEMP TABLE h_inc AS SELECT * FROM hermes_increases LIMIT 0;
{"INSERT INTO h_inc VALUES " + hinc_sql + ";" if hinc_sql else ""}
INSERT INTO hermes_increases SELECT * FROM h_inc;
DELETE FROM hours WHERE source = '{HSOURCE}' AND {HW};
INSERT INTO hours
  WITH k AS (SELECT i.hour, i.side, coalesce(m.price_key, i.model) AS model, m.price_key,
      sum(i.api_call_count) AS n, sum(i.input_tokens) AS it, sum(i.cache_write_tokens) AS w1,
      sum(i.cache_read_tokens) AS cr, sum(i.output_tokens) AS o, bool_or(i.approximate) AS ap
    FROM hermes_increases i LEFT JOIN model_names m ON m.hermes_model = i.model WHERE {HW} AND {HP} GROUP BY ALL),
  p AS (SELECT k.*, p.price_key IS NOT NULL AS priced, it * p.usd_input / 1e6 AS d_in,
      w1 * p.usd_write_1h / 1e6 AS d_cw, cr * p.usd_cache_read / 1e6 AS d_cr, o * p.usd_output / 1e6 AS d_out
    FROM k LEFT JOIN prices p ON p.price_key = k.price_key)
  SELECT '{HSOURCE}', hour, side, model, sum(n), sum(it), 0, sum(w1), sum(cr), sum(o),
    CASE WHEN bool_and(priced) THEN sum(d_in) END, CASE WHEN bool_and(priced) THEN sum(d_cw) END,
    CASE WHEN bool_and(priced) THEN sum(d_cr) END, CASE WHEN bool_and(priced) THEN sum(d_out) END,
    CASE WHEN bool_and(priced) THEN sum(d_in) + sum(d_cw) + sum(d_cr) + sum(d_out) END, bool_or(ap)
  FROM p GROUP BY hour, side, model;
{"DELETE FROM transcript_files WHERE path IN (" + ",".join(q(p) for p in touched) + ");" if touched else ""}
{"INSERT INTO transcript_files VALUES " + files_sql + ";" if files_sql else ""}
COMMIT;
SELECT s, coalesce(sum(responses), 0), round(coalesce(sum(usd), 0), 2), coalesce(bool_or(usd IS NULL), false)
  FROM (VALUES ('{SOURCE}'), ('{HSOURCE}')) v(s) LEFT JOIN hours h ON h.source = v.s AND h.hour >= TIMESTAMP '{start_s}'
  GROUP BY s ORDER BY s;
"""
    r = duck(sql, extra=["-list", "-noheader", "-separator", " "])
    if r.returncode:
        raise MeterError("refresh failed, nothing written: " + r.stderr.strip())
    tot = {l.split()[0]: l.split()[1:] for l in r.stdout.splitlines() if len(l.split()) == 4}
    cc, he = tot.get(SOURCE, ["?"] * 3), tot.get(HSOURCE, ["?"] * 3)
    for n in hnotes:
        note(n)
    if QUIET:
        return
    print(f"refresh{' (rebuild)' if rebuild else ''}: claude code {stats['changed']} files read "
          f"({stats['reread']} from the start), {len(rows)} responses; hermes {hst['booked']} increases "
          f"({hst['approx']} approximate), {hst['down']} went down, {hst['old']} old stored; since {start_s}: "
          f"claude code {cc[0]} responses ${cc[1]}, hermes {he[0]} responses ${he[1]}"
          f"{' (some models unpriced)' if he[2] == 'true' else ''}; {time.time() - t0:.2f} s")
    print(profiles_text())


def profiles_text():
    """One line naming the Hermes databases read at the last read: the main one and the profiles."""
    if not SOURCES["hermes"]:
        return "hermes databases: none read (Hermes switched off)"
    if not HERMES_PROFILES:
        return "hermes databases: the main one only (hermes_profiles is false in settings.json)"
    t = "hermes databases: the main one + %d profile%s" % (len(PROFILES_READ), "" if len(PROFILES_READ) == 1 else "s")
    t += (" (" + ", ".join(PROFILES_READ) + ")") if PROFILES_READ else ""
    if PROFILES_NOT_READ:
        t += "; not read: " + ", ".join("%s (%s)" % kv for kv in sorted(PROFILES_NOT_READ.items()))
    return t


# ---------------------------------------------------------------- check (Claude Code counting as before step 1)

def week_start_of(t):
    """The macro week_start_of in Python: the latest Friday 06:00 at or before t (local wall clock, no time zone)."""
    d = t - timedelta(days=4, hours=6)
    return datetime.combine(d.date() - timedelta(days=d.weekday()), datetime.min.time()) + timedelta(days=4, hours=6)


def check(cutoff_arg):
    now = datetime.now().astimezone()
    cutoff = datetime.fromisoformat(cutoff_arg).astimezone() if cutoff_arg else now
    cut = cutoff.replace(tzinfo=None)                       # local wall clock, as in hours
    week = week_start_of(cut - timedelta(microseconds=1))  # the week of the last counted moment
    first_day = cutoff.date() - timedelta(days=6)
    # rows are stored from the earlier of the window's first day and the start of the week (with a cutoff on a
    # Friday up to 06:00 the week starts a day before the window)
    start = min(datetime.combine(first_day, datetime.min.time()), week)
    # The audit against hours covers whole hours only: from week_start to the start of the cutoff's hour. hours
    # holds whole hours, so its row for the cutoff's hour can hold responses after a past cutoff; the check
    # therefore counts its own responses to that same boundary, not to the cutoff.
    audit_end = max(week, cut.replace(minute=0, second=0, microsecond=0))
    prices, pcols, psig = load_prices()

    files, bad, seen = [], 0, {}
    # a file last written before this moment cannot hold a response after it: 7 days back as before step 4,
    # or further when the stored rows start earlier
    limit = min(now.timestamp() - 7 * 86400, start.timestamp())
    cc_on, he_on = SOURCES["claude_code"], SOURCES["hermes"]
    which = "both" if cc_on and he_on else SOURCE if cc_on else HSOURCE if he_on else "none"   # the sources counted
    for d, _, names in (os.walk(ROOT) if cc_on else ()):   # Claude Code switched off: not read at all
        for n in names:
            p = os.path.join(d, n)
            if n.endswith(".jsonl") and os.path.getmtime(p) >= limit:
                files.append(p)
    for f in files:
        side = "subagent" if "/subagents/" in f else "main"
        for line in open(f, errors="replace"):
            try:
                d = json.loads(line)
            except Exception:
                bad += 1
                continue
            r = parse_usage(d)
            if r is None:
                continue
            mid, ts, model, t = r
            if ts >= cutoff:
                continue
            rec = (ts.replace(tzinfo=None), side, model, *t)
            if mid not in seen or rec[7] > seen[mid][7]:   # one response per message id, largest output wins
                seen[mid] = rec

    agg = collections.defaultdict(lambda: [0] * 6 + [0.0] * 5 + [True])
    audit_n, audit_usd = 0, 0.0
    for ts, side, model, *t in seen.values():
        key = price_key(model, t)
        usd = [t[i] * float(prices[key][KINDS[i]]) / 1e6 for i in range(5)] if key in prices else None
        if week <= ts < audit_end:
            audit_n += 1
            audit_usd += sum(usd) if usd else 0.0   # like hours: a model without a price adds no dollars
        if ts < start:
            continue
        a = agg[(week_start_of(ts), ts.date(), side, model)]   # a Friday becomes two rows: before and from 06:00
        a[0] += 1
        for i in range(5):
            a[i + 1] += t[i]
        if usd:
            for i in range(5):
                a[6 + i] += usd[i]
        else:
            a[11] = False  # price unknown

    # temporary file next to the database, never in the system temp folder (under Hermes that is in ~/.hermes)
    tmp = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, newline="", dir=os.path.dirname(DB))
    w = csv.writer(tmp)
    w.writerow(["week_start", "day", "side", "model", "responses", "input_tokens", "cache_write_5m_tokens",
                "cache_write_1h_tokens", "cache_read_tokens", "output_tokens", "usd_input", "usd_cache_write",
                "usd_cache_read", "usd_output", "usd"])
    for (ws, day, side, model), a in sorted(agg.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        usd = [a[6], a[7] + a[8], a[9], a[10]] if a[11] else [None] * 4
        w.writerow([ws.strftime("%Y-%m-%d %H:%M:%S"), day.isoformat(), side, model] + a[:6]
                   + ["" if x is None else round(x, 6) for x in usd] + ["" if not a[11] else round(sum(usd), 6)])
    tmp.close()

    T = lambda x: "TIMESTAMP '%s'" % x.strftime("%Y-%m-%d %H:%M:%S.%f")
    ws_sql, cday = T(week), cutoff.date().isoformat()
    cols = ("week_start, day, source, side, model, responses, input_tokens, cache_write_5m_tokens, "
            "cache_write_1h_tokens, cache_read_tokens, output_tokens, usd_input, usd_cache_write, usd_cache_read, "
            "usd_output, usd")
    sql = f"""
{HOURS_SCHEMA}
BEGIN;
{CHECKS_SCHEMA}
COMMIT;
{prices_sql(pcols, psig, mark=False)}
{VIEWS}
CREATE TEMP TABLE model_names AS SELECT * FROM read_csv({q(MODEL_NAMES_CSV)}, header=true, all_varchar=true);
CREATE TEMP TABLE new_rows AS SELECT '{SOURCE}' AS source, * FROM read_csv({q(tmp.name)}, header=true,
  columns={{'week_start':'TIMESTAMP','day':'DATE','side':'VARCHAR','model':'VARCHAR','responses':'BIGINT',
  'input_tokens':'BIGINT','cache_write_5m_tokens':'BIGINT','cache_write_1h_tokens':'BIGINT',
  'cache_read_tokens':'BIGINT','output_tokens':'BIGINT','usd_input':'DOUBLE','usd_cache_write':'DOUBLE',
  'usd_cache_read':'DOUBLE','usd_output':'DOUBLE','usd':'DOUBLE'}});
-- Hermes rows come from the ledger hermes_increases, priced exactly as the Hermes rows of hours (mapped model
-- name, cache write at the 1 hour price, NULL dollars for a model without a price). Hermes cannot be recounted
-- independently for a past moment: state.db keeps only running counters per session and model, not one row per
-- response, so the ledger the refreshes wrote is the only record of when Hermes usage happened. Up to the cutoff
-- means: the increase's last request (last_seen) is before the cutoff. Hermes switched off: no Hermes rows.
{"" if he_on else "/* Hermes switched off in settings.json"}
INSERT INTO new_rows
  WITH k AS (SELECT i.hour, i.side, coalesce(m.price_key, i.model) AS model, m.price_key,
      sum(i.api_call_count) AS n, sum(i.input_tokens) AS it, sum(i.cache_write_tokens) AS w1,
      sum(i.cache_read_tokens) AS cr, sum(i.output_tokens) AS o
    FROM hermes_increases i LEFT JOIN model_names m ON m.hermes_model = i.model
    WHERE i.hour >= {T(start)} AND i.last_seen < {T(cut)}
      AND {"true" if HERMES_PROFILES else "NOT contains(i.session_id, '/')"} GROUP BY ALL),
  p AS (SELECT k.*, p.price_key IS NOT NULL AS priced, it * p.usd_input / 1e6 AS d_in,
      w1 * p.usd_write_1h / 1e6 AS d_cw, cr * p.usd_cache_read / 1e6 AS d_cr, o * p.usd_output / 1e6 AS d_out
    FROM k LEFT JOIN prices p ON p.price_key = k.price_key)
  SELECT '{HSOURCE}', week_start_of(hour), hour::DATE, side, model, sum(n), sum(it), 0, sum(w1), sum(cr),
    sum(o), CASE WHEN bool_and(priced) THEN sum(d_in) END, CASE WHEN bool_and(priced) THEN sum(d_cw) END,
    CASE WHEN bool_and(priced) THEN sum(d_cr) END, CASE WHEN bool_and(priced) THEN sum(d_out) END,
    CASE WHEN bool_and(priced) THEN sum(d_in) + sum(d_cw) + sum(d_cr) + sum(d_out) END
  FROM p GROUP BY week_start_of(hour), hour::DATE, side, model;
{"" if he_on else "*/"}
-- the week's dollars leave out not counted models (as current_week); check_rows keep every model
CREATE TEMP VIEW new_rows_flagged AS SELECT r.*, coalesce(p.counted, true) AS counted FROM new_rows r
  LEFT JOIN (SELECT price_key, bool_and(counted_flag(counted)) AS counted FROM prices GROUP BY price_key) p
    ON p.price_key = r.model;
CREATE TEMP TABLE audit AS SELECT coalesce(sum(responses), 0)::BIGINT AS n, coalesce(sum(usd), 0) AS usd FROM hours
  WHERE source = '{SOURCE}' AND hour >= {ws_sql} AND hour < {T(audit_end)} AND {"true" if cc_on else "false"};
BEGIN;
SET VARIABLE cid = (SELECT coalesce(max(check_id), 0) + 1 FROM checks);
INSERT INTO check_rows (check_id, {cols}) SELECT getvariable('cid'), {cols} FROM new_rows;
INSERT INTO checks (check_id, checked_at, cutoff_at, window_first_day, window_last_day, files_read, unparsed_lines,
    responses, usd_window, usd_cutoff_day, prices_read_on, week_start, source, usd_week_claude_code,
    usd_week_hermes, usd_week, agrees_with_hours)
  WITH r AS (SELECT
      coalesce(sum(responses) FILTER (WHERE source = '{SOURCE}' AND day >= DATE '{first_day}'), 0) AS responses,
      sum(usd) FILTER (WHERE source = '{SOURCE}' AND day >= DATE '{first_day}') AS usd_window,
      sum(usd) FILTER (WHERE source = '{SOURCE}' AND day = DATE '{cday}') AS usd_cutoff_day,
      coalesce(sum(usd) FILTER (WHERE source = '{SOURCE}' AND week_start = {ws_sql} AND counted), 0) AS cc,
      coalesce(sum(usd) FILTER (WHERE source = '{HSOURCE}' AND week_start = {ws_sql} AND counted), 0) AS he
    FROM new_rows_flagged)
  SELECT getvariable('cid'), TIMESTAMP '{now:%Y-%m-%d %H:%M:%S}', TIMESTAMP '{cutoff:%Y-%m-%d %H:%M:%S}',
    DATE '{first_day}', DATE '{cday}', {len(files)}, {bad}, r.responses, r.usd_window, r.usd_cutoff_day,
    (SELECT max(read_on) FROM prices), {ws_sql}, '{which}', r.cc, r.he, r.cc + r.he,
    a.n = {audit_n} AND abs(a.usd - {audit_usd!r}) < 0.01
  FROM r, audit a;
COMMIT;
SELECT 'C', check_id, strftime(cutoff_at, '%Y-%m-%d %H:%M:%S'), strftime(week_start, '%Y-%m-%d %H:%M'),
  usd_week_claude_code, usd_week_hermes, usd_week, agrees_with_hours FROM checks WHERE check_id = getvariable('cid');
SELECT 'A', n, usd FROM audit;
SELECT 'U', coalesce(string_agg(DISTINCT model || ' (' || replace(source, '_', ' ') || ')', ', '), '')
  FROM new_rows WHERE week_start = {ws_sql} AND usd IS NULL;
SELECT 'N', coalesce(string_agg(model || ' (' || replace(source, '_', ' ') || ') $' || printf('%.2f', usd), ', '
    ORDER BY source, model), '')
  FROM (SELECT source, model, sum(usd) AS usd FROM new_rows_flagged WHERE week_start = {ws_sql} AND NOT counted
        GROUP BY ALL);
"""
    r = duck(sql, extra=["-list", "-noheader", "-separator", SEP])
    os.unlink(tmp.name)
    if r.returncode:
        raise MeterError("check failed, nothing stored: " + r.stderr.strip())
    out = {f[0]: f[1:] for f in (l.split(SEP) for l in r.stdout.splitlines()) if len(f) > 1}
    cid, cutoff_at, ws, cc, he, tot, agrees = out["C"]
    hours_n, hours_usd = out["A"]
    print(f"check {cid} as of {cutoff_at}: week from {ws}")
    print(f"  claude code ${float(cc):.2f}, hermes ${float(he):.2f}, total for the week so far ${float(tot):.2f}")
    if which != "both":
        print(f"  sources switched off in settings.json and left out: "
              f"{', '.join(n for n, on in (('claude code', cc_on), ('hermes', he_on)) if not on)}")
    print(f"  models without a price this week: {out['U'][0] or 'none'}")
    if out.get("N", [""])[0]:
        print(f"  not counted in the week's total (counted = no in prices.csv): {out['N'][0]}")
    print(f"  {'agrees with hours' if agrees == 'true' else 'DOES NOT AGREE with hours'}: claude code "
          f"{week:%Y-%m-%d %H:%M} to {audit_end:%Y-%m-%d %H:%M} (whole hours): this check {audit_n} responses "
          f"${audit_usd:.6f}, hours {hours_n} responses ${float(hours_usd):.6f}")


# ---------------------------------------------------------------- the Claude subscription's own limits
# The percent used and reset times that Claude Code's /usage screen shows. They only pass through: no dollar figure
# uses them. Two places, in this order:
#   1. ~/.claude.json, key cachedUsageUtilization: the copy Claude Code keeps of its last answer (opened for reading).
#   2. When that copy is older than LIMITS_EVERY: the program `claude` is started without a prompt and asked its
#      control request get_usage. Claude Code makes the request to Anthropic with its own login; this script never
#      reads, sees or stores a login, and no message goes to a model.
# The last good values and the time of the last try are kept in usage_limits.json next to the database, so all
# processes together try at most once in LIMITS_EVERY seconds. Another database (--db) never asks: a test or a
# trial run on a copy makes no request (CLAUDE_METER_CLAUDE, a stand-in program, is for tests).
LIMITS_EVERY = 300        # seconds between two tries, also after a failed one
LIMITS_TIMEOUT = 20       # seconds an answer may take
LIMITS_FILE = os.path.splitext(DB)[0] + "_limits.json"
LIMITS_PENDING = "no answer yet"      # kept while a try runs; another process then waits for its result
CLAUDE_PLACES = ["~/.local/bin/claude", "~/.claude/local/claude", "/opt/homebrew/bin/claude", "/usr/local/bin/claude"]
CLAUDE_ARGS = ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--tools", "",
               "--setting-sources", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
               "--disable-slash-commands", "--no-session-persistence"]
CLAUDE_ASK = {"type": "control_request", "request_id": "limits", "request": {"subtype": "get_usage", "skip_behaviors": True}}


class LimitsError(Exception):
    """The limits could not be read; the text is shown in the menu. Never holds output of another program."""


def limit_rows(u):
    """Claude Code's usage answer -> [{"kind", "name", "percent", "resets_at" (unix time or None)}]. Only these
    fields are taken; anything unexpected is left out."""
    u = u if isinstance(u, dict) else {}
    found = u.get("limits") if isinstance(u.get("limits"), list) else []
    if not found:                                # the older form: one key per limit
        found = [dict(u[k], kind=kind, percent=u[k].get("utilization")) for k, kind in
                 (("five_hour", "session"), ("seven_day", "weekly_all")) if isinstance(u.get(k), dict)]
    rows = []
    for x in found:
        if not isinstance(x, dict) or not isinstance(x.get("kind"), str):
            continue
        pc = x.get("percent")
        if isinstance(pc, bool) or not isinstance(pc, (int, float)) or not 0 <= pc < 10000:
            continue
        scope = x.get("scope") if isinstance(x.get("scope"), dict) else {}
        model = scope.get("model") if isinstance(scope.get("model"), dict) else {}
        what = next((v for v in (model.get("display_name"), scope.get("surface")) if isinstance(v, str) and v), None)
        name = {"session": "session (5 hours)", "weekly_all": "week, all models"}.get(x["kind"])
        name = name or ("week, " + (what or "one model") if x["kind"] == "weekly_scoped" else x["kind"].replace("_", " "))
        try:
            reset = datetime.fromisoformat(x["resets_at"].replace("Z", "+00:00")).timestamp()
        except (KeyError, AttributeError, ValueError):
            reset = None
        rows.append(dict(kind=x["kind"], name=name[:60], percent=int(round(pc)), resets_at=reset))
    return rows


def claude_code_copy():
    """-> (rows, unix time they were fetched) from ~/.claude.json, or ([], 0) when it holds none for the account that
    is signed in now. LimitsError when Claude Code is not signed in here. No other value leaves this function."""
    try:
        with open(os.path.expanduser("~/.claude.json"), encoding="utf-8") as f:
            d = json.load(f)
    except FileNotFoundError:
        raise LimitsError("Claude Code is not set up on this computer")
    except (OSError, ValueError):
        raise LimitsError("Claude Code's file .claude.json could not be read")
    account = d.get("oauthAccount") if isinstance(d, dict) else None
    if not isinstance(account, dict):
        raise LimitsError("Claude Code is not signed in with a Claude subscription")
    c = d.get("cachedUsageUtilization")
    if not isinstance(c, dict) or c.get("accountUuid") != account.get("accountUuid"):
        return [], 0
    t = c.get("fetchedAtMs")
    if isinstance(t, bool) or not isinstance(t, (int, float)) or t / 1000 > time.time() + 60:
        return [], 0
    return limit_rows(c.get("utilization")), t / 1000


def ask_claude_code():
    """Start `claude`, ask get_usage, -> rows. The child gets a short list of environment variables, so an API key or
    another address set in the shell is not used."""
    given = os.environ.get("CLAUDE_METER_CLAUDE")
    prog = given or next((p for p in map(os.path.expanduser, CLAUDE_PLACES) if os.access(p, os.X_OK)), None) \
        or shutil.which("claude")
    if not prog:
        raise LimitsError("the program claude was not found")
    env = {k: os.environ[k] for k in ("HOME", "PATH", "USER", "LOGNAME", "TMPDIR", "LANG") if k in os.environ}
    env.update(DISABLE_TELEMETRY="1", DISABLE_ERROR_REPORTING="1", DISABLE_AUTOUPDATER="1")
    try:
        r = subprocess.run([prog] + CLAUDE_ARGS, input=json.dumps(CLAUDE_ASK) + "\n", stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, universal_newlines=True, timeout=LIMITS_TIMEOUT, env=env, cwd="/")
    except subprocess.TimeoutExpired:
        raise LimitsError("Claude Code did not answer within %d seconds" % LIMITS_TIMEOUT)
    except (OSError, ValueError):
        raise LimitsError("the program claude could not be started")
    for l in r.stdout.splitlines():
        try:
            d = json.loads(l)
        except ValueError:
            continue
        a = d.get("response") if isinstance(d, dict) and d.get("type") == "control_response" else None
        if isinstance(a, dict):
            body = a.get("response") if isinstance(a.get("response"), dict) else {}
            rows = limit_rows(body.get("rate_limits"))
            if a.get("subtype") == "success" and rows:
                return rows
            raise LimitsError("Claude Code gave no limits")
    raise LimitsError("Claude Code gave no answer (exit code %d)" % r.returncode)


class Limits:
    """The last good values, and one try at a time in a thread of its own: counting never waits for it."""

    def __init__(self):
        self.kept, self.thread = self.load(), None

    @staticmethod
    def load():
        k = {}
        try:
            with open(LIMITS_FILE, encoding="utf-8") as f:
                k = json.load(f)
        except (OSError, ValueError):
            pass
        k = k if isinstance(k, dict) else {}
        num = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0
        rows = [r for r in (k.get("rows") if isinstance(k.get("rows"), list) else []) if isinstance(r, dict)
                and isinstance(r.get("name"), str) and isinstance(r.get("kind"), str)
                and isinstance(r.get("percent"), int) and isinstance(r.get("resets_at"), (int, float, type(None)))]
        return dict(tried_at=num(k.get("tried_at")), read_at=num(k.get("read_at")) if rows else 0, rows=rows,
                    error=k.get("error") if isinstance(k.get("error"), str) else None)

    @staticmethod
    def due(k):
        return not 0 <= time.time() - k["tried_at"] < LIMITS_EVERY    # a time ahead of the clock counts as due

    def save(self, k):
        with tempfile.NamedTemporaryFile("w", suffix=".tmp", delete=False, dir=os.path.dirname(DB)) as f:
            json.dump(k, f)
        os.replace(f.name, LIMITS_FILE)          # at once: a reader never sees half a file

    def start(self):
        """Start a try when one is due, or take over the result of one that runs in another process."""
        if (LIMITS_ON and LIMITS_MAY_ASK and (self.due(self.kept) or self.kept["error"] == LIMITS_PENDING)
                and not (self.thread and self.thread.is_alive())):
            self.thread = threading.Thread(target=self.one_try, daemon=True)
            self.thread.start()

    def one_try(self):
        k = dict(self.kept)
        try:
            lock = os.open(LIMITS_FILE + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX)
                k = self.load()
                if self.due(k):                  # else another process tried meanwhile: take over what it found
                    k.update(tried_at=time.time(), error=LIMITS_PENDING)
                    self.save(k)                 # before the request: a crash here does not ask again at once
                    try:
                        k["rows"], k["read_at"] = self.read()
                        k["error"] = None
                    except LimitsError as e:
                        k["error"] = str(e)      # the last good values stay, with their time
                    self.save(k)
            finally:
                os.close(lock)                   # frees the lock
        except Exception as e:                   # also a full disk or no right to write: never stops the meter
            k.update(tried_at=time.time(), error="could not be read or kept (%s)" % type(e).__name__)
        self.kept = k

    @staticmethod
    def read():
        rows, t = claude_code_copy()
        if rows and time.time() - t < LIMITS_EVERY:
            return rows, t
        asked = ask_claude_code()
        rows, t = claude_code_copy()             # Claude Code may answer from its copy: then the copy's time is true
        return asked, (t if rows == asked else time.time())

    def state(self):
        """For the JSON line. Times are local; passed: that limit was reset after the values were read."""
        if not (LIMITS_ON and LIMITS_MAY_ASK):
            return dict(on=False, read_at=None, age_minutes=None, error=None, rows=[])
        k, now = self.kept, time.time()
        loc = lambda t: datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S")
        return dict(on=True, read_at=loc(k["read_at"]) if k["rows"] else None,
                    age_minutes=max(0, int((now - k["read_at"]) / 60)) if k["rows"] else None, error=k["error"],
                    rows=[dict(kind=r["kind"], name=r["name"], percent=r["percent"],
                               resets_at=None if r["resets_at"] is None else loc(round(r["resets_at"])),
                               passed=r["resets_at"] is not None and r["resets_at"] <= now) for r in k["rows"]])


LIMITS_MAY_ASK = bool(os.environ.get("CLAUDE_METER_CLAUDE")) or DB == os.path.join(HERE, "usage.duckdb")
LIMITS = Limits()


# ---------------------------------------------------------------- status line and watch (the menu bar reads these)

T0 = time.time()
FAKE_NOW = os.environ.get("CLAUDE_METER_FAKE_NOW")   # tests only: local time to pretend at start, then running on
HERMES_NOTE = "Hermes cache writes: Claude models at the 1 hour price, OpenAI models at the 30 minute price"
PRICES_OLD_DAYS = 30                                 # prices read longer ago than this are marked old
SKIP = ("time", "hours_left")                        # fields that alone do not make a new line


def now_local():
    """Local wall clock time without time zone (as in hours). With CLAUDE_METER_FAKE_NOW set (tests only) the
    clock starts at that time when the process starts and runs on with the real clock."""
    if FAKE_NOW:
        return datetime.fromisoformat(FAKE_NOW) + timedelta(seconds=time.time() - T0)
    return datetime.now()


def week_views():
    """-> (sql run before the status query, name of the current week view, name of the by model view). Normally
    the views current_week and current_week_by_model as stored. With a pretend time, the same view text with
    localtimestamp replaced by that time, as temporary views of this one duckdb run (the stored views stay
    as they are)."""
    if not FAKE_NOW:
        return "", "current_week", "current_week_by_model"
    lit = "TIMESTAMP '%s'" % now_local().strftime("%Y-%m-%d %H:%M:%S.%f")
    body = VIEWS_BODY[VIEWS_BODY.index("CREATE OR REPLACE VIEW current_week AS"):]
    for old, new in (("CREATE OR REPLACE VIEW current_week_by_model", "CREATE TEMP VIEW fake_current_week_by_model"),
                     ("CREATE OR REPLACE VIEW current_week", "CREATE TEMP VIEW fake_current_week"),
                     ("JOIN current_week c", "JOIN fake_current_week c")):
        assert body.count(old) == 1, old
        body = body.replace(old, new)
    assert body.count("localtimestamp") == 2
    return body.replace("localtimestamp", lit), "fake_current_week", "fake_current_week_by_model"


def status():
    """This week's figures from the views (one read-only duckdb run) -> dict, without time and ok."""
    pre, cw, cwm = week_views()
    ts = "'%Y-%m-%d %H:%M:%S'"
    sql = f"""{pre}
SELECT 'W', strftime(week_start, {ts}), strftime(week_end, {ts}), hours_left, usd, usd_today, usd_claude_code,
  usd_hermes, usd_main, usd_subagents, usd_input, usd_cache_write, usd_cache_read, usd_output, responses, approximate,
  coalesce(strftime(last_hour, {ts}), 'NULL'), usd_not_counted FROM {cw};
SELECT 'M', source, side, coalesce(model, '(none)'), responses, coalesce(usd::VARCHAR, 'NULL'),
  coalesce(input_tokens, 0) + coalesce(cache_write_5m_tokens, 0) + coalesce(cache_write_1h_tokens, 0)
  + coalesce(cache_read_tokens, 0) + coalesce(output_tokens, 0) > 0, counted FROM {cwm};
SELECT 'P', coalesce(min(read_on)::VARCHAR, 'NULL') FROM prices;
SELECT 'C', check_id, strftime(cutoff_at, {ts}), coalesce(usd_week::VARCHAR, 'NULL'),
  coalesce(agrees_with_hours::VARCHAR, 'NULL') FROM checks ORDER BY check_id DESC LIMIT 1;
"""
    r = duck(sql, readonly=True, extra=["-list", "-noheader", "-separator", SEP])
    if r.returncode:
        raise MeterError("could not read " + DB + ": " + r.stderr.strip())
    out = collections.defaultdict(list)
    for l in r.stdout.splitlines():
        f = l.split(SEP)
        out[f[0]].append(f[1:])
    w = out["W"][0]
    st = dict(week_start=w[0], week_end=w[1], hours_left=float(w[2]))
    for i, k in enumerate(["usd", "usd_today", "usd_claude_code", "usd_hermes", "usd_main", "usd_subagents",
                           "usd_input", "usd_cache_write", "usd_cache_read", "usd_output"]):
        st[k] = float(w[3 + i])
    st.update(responses=int(w[13]), approximate=w[14] == "true", last_hour=None if w[15] == "NULL" else w[15])
    rows = [(dict(source=m[0], side=m[1], model=m[2], responses=int(m[3]), usd=None if m[4] == "NULL" else float(m[4])),
             m[5] == "true", m[6] != "false") for m in out["M"]]
    st["by_model"] = [d for d, used, counted in rows if counted]
    # a model without a price row has no counted flag: it is counted, so the total is incomplete
    st["unpriced"] = sorted({d["model"] for d, used, counted in rows if d["usd"] is None and used and counted})
    st["incomplete"] = bool(st["unpriced"])
    st["not_counted"] = [d for d, used, counted in rows if not counted and (used or d["responses"])]
    st["usd_not_counted"] = float(w[16])
    st["prices_read_on"] = None if out["P"][0][0] == "NULL" else out["P"][0][0]
    age = None if st["prices_read_on"] is None else (
        now_local().date() - datetime.strptime(st["prices_read_on"], "%Y-%m-%d").date()).days
    st["prices_age_days"] = age
    st["prices_old"] = age is not None and age > PRICES_OLD_DAYS
    st["hermes_cache_write_note"] = HERMES_NOTE
    c = out["C"][0] if out["C"] else None
    st["last_check"] = c and dict(check_id=int(c[0]), cutoff_at=c[1], usd_week=None if c[2] == "NULL" else float(c[2]),
                                  agrees_with_hours=None if c[3] == "NULL" else c[3] == "true")
    for k, f in ((SOURCE, "usd_claude_code"), (HSOURCE, "usd_hermes")):
        if not SOURCES[k]:
            st[f] = None                 # switched off: left out of the line (and of every total, by the views)
    return st


def refresh_retry():
    """refresh(); a refresh that ran next to another one (a check from the dropdown) can find hermes_sessions
    changed since it read it and then writes nothing; it is simply run again, up to 3 times."""
    for i in range(3):
        try:
            return refresh()
        except MeterError as e:
            if "changed since it was read" not in str(e) or i == 2:
                raise


def hours_left_at(week_end, n):
    """Real elapsed hours from n to week_end (both local wall clock), as hours_left in current_week."""
    return (datetime.strptime(week_end, "%Y-%m-%d %H:%M:%S").astimezone().timestamp() - n.astimezone().timestamp()) / 3600


def line(st, n, ok=True, error=None):
    d = dict(time=n.strftime("%Y-%m-%dT%H:%M:%S"))
    d.update(st)
    d.update(ok=ok, error=error, sources=sources_state())
    d["hermes_profiles"] = dict(on=HERMES_PROFILES, read=list(PROFILES_READ), not_read=dict(PROFILES_NOT_READ))
    d["claude_limits"] = LIMITS.state()
    return d


EMPTY = dict.fromkeys(["week_start", "week_end", "hours_left", "usd", "usd_today", "usd_claude_code", "usd_hermes",
                       "usd_main", "usd_subagents", "usd_input", "usd_cache_write", "usd_cache_read", "usd_output",
                       "responses", "approximate", "last_hour", "by_model", "unpriced", "incomplete", "not_counted",
                       "usd_not_counted", "prices_read_on", "prices_age_days", "prices_old", "hermes_cache_write_note",
                       "last_check"])


def cycle(first):
    """One refresh and one status read. -> (figures, error text or None)."""
    if not first and not os.path.exists(DB):
        raise MeterError("database not found: " + DB)   # never start a new empty one while watching
    refresh_retry()
    st = status()
    return st, ("Hermes not read: " + HERMES_ERROR) if HERMES_ERROR else None


def run_status():
    n = now_local()
    LIMITS.start()                               # runs beside the counting
    try:
        st, err = cycle(True)
        if LIMITS.thread:
            LIMITS.thread.join(LIMITS_TIMEOUT / 2)   # a slow answer is left out, the figures are printed
        print(json.dumps(line(st, n, err is None, err)), flush=True)
    except MeterError as e:
        print(json.dumps(line(EMPTY, n, False, str(e))), flush=True)
        sys.exit(1)


class Tree:
    """Sizes and modification times of the .jsonl files and the folders under the transcript root, kept
    between looks. A look stats every known folder and file (stat does not open the file); a folder is listed
    again only when its own modification time changed (a file or folder was added, removed or renamed in it)."""

    def __init__(self, root):
        self.root, self.dirs, self.files = root, {}, {}
        self.scan(root)

    def scan(self, d):
        try:
            self.dirs[d] = os.stat(d).st_mtime_ns
            entries = list(os.scandir(d))
        except OSError:
            self.dirs.pop(d, None)
            return
        seen = set()
        for e in entries:
            seen.add(e.path)
            try:
                if e.is_dir(follow_symlinks=False):   # as os.walk in refresh: symbolic links to folders not followed
                    if e.path not in self.dirs:
                        self.scan(e.path)
                elif e.name.endswith(".jsonl") and e.path not in self.files:
                    st = os.stat(e.path)
                    self.files[e.path] = (st.st_size, st.st_mtime_ns, st.st_ino)
            except OSError:
                pass
        for p in [p for p in self.files if os.path.dirname(p) == d and p not in seen]:
            del self.files[p]
        for p in [p for p in self.dirs if os.path.dirname(p) == d and p not in seen]:
            self.drop(p)

    def drop(self, d):
        for p in [p for p in self.dirs if p == d or p.startswith(d + os.sep)]:
            del self.dirs[p]
        for p in [p for p in self.files if p.startswith(d + os.sep)]:
            del self.files[p]

    def look(self):
        """-> True when anything changed since the last look."""
        changed = False
        if self.root not in self.dirs:           # root missing at the last look
            self.scan(self.root)
            return self.root in self.dirs
        for d, m in list(self.dirs.items()):
            if d not in self.dirs:
                continue                         # dropped with its parent in this look
            try:
                mt = os.stat(d).st_mtime_ns
            except OSError:
                self.drop(d)
                changed = True
                continue
            if mt != m:
                self.scan(d)
                changed = True
        for f, sig in list(self.files.items()):
            try:
                st = os.stat(f)
            except OSError:
                del self.files[f]
                changed = True
                continue
            if (st.st_size, st.st_mtime_ns, st.st_ino) != sig:
                self.files[f] = (st.st_size, st.st_mtime_ns, st.st_ino)
                changed = True
        return changed


def file_sig(*paths):
    out = []
    for p in paths:
        try:
            st = os.stat(p)
            out.append((st.st_size, st.st_mtime_ns, st.st_ino))
        except OSError:
            out.append(None)
    return out


def hermes_rows_sum():
    """Checksum of the rows a refresh reads from state.db (opened read-only), or None when it cannot be read.
    Hermes writes its database for many reasons; only a change in these rows needs a refresh."""
    t, rows = read_hermes()
    if t is None or HERMES_ERROR:
        return None
    return hashlib.md5(repr((rows, sorted(PROFILES_NOT_READ))).encode()).hexdigest()


WATCH_STATS = collections.Counter()


def stop(*a):
    """SIGTERM or SIGINT: exit at once. SystemExit raised inside subprocess.run also kills a running duckdb."""
    if os.environ.get("CLAUDE_METER_WATCH_STATS"):   # tests only: counts on stderr
        print("watch stats: refreshes %d, duckdb starts %d, lines %d" % (WATCH_STATS["refreshes"], DUCK_STARTS[0],
              WATCH_STATS["lines"]), file=sys.stderr, flush=True)
    sys.exit(0)


def run_watch(interval):
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    ppid = os.getppid()
    stats = WATCH_STATS
    out = sys.stdout

    def emit(d):
        try:
            out.write(json.dumps(d) + "\n")
            out.flush()
        except (BrokenPipeError, ValueError):
            os._exit(0)      # standard output closed: the reader is gone
        stats["lines"] += 1

    tree = Tree(ROOT) if SOURCES["claude_code"] else None
    hfiles = lambda: [p + x for _, p in hermes_dbs() for x in ("", "-wal")]   # every Hermes database read
    hsig, dsig = (hfiles(), file_sig(*hfiles())), None
    psig = file_sig(PRICES_CSV, MODEL_NAMES_CSV)
    ssig = file_sig(SETTINGS)
    hsum_done = hsum_now = None
    good, shown, last_key, last_print, err = None, None, None, 0.0, None
    n = now_local()
    week, day = week_start_of(n), n.date()
    need, first = True, True
    while True:
        n = now_local()
        if week_start_of(n) != week or n.date() != day:
            week, day, need = week_start_of(n), n.date(), True
        s = file_sig(SETTINGS)
        if s != ssig:                            # settings.json changed (a source switched, a path): read it again
            ssig, old = s, (SOURCES, ROOT, HERMES_DB, HERMES_PROFILES)
            apply_settings()
            if (SOURCES, ROOT, HERMES_DB, HERMES_PROFILES) != old:
                tree = Tree(ROOT) if SOURCES["claude_code"] else None
                hsig, hsum_now, need = None, None, True
        if tree and tree.look():
            need = True
        h = (hfiles(), file_sig(*hfiles())) if SOURCES["hermes"] else hsig   # a profile found or gone counts too
        if h != hsig:
            hsig, hsum_now = h, hermes_rows_sum()
            if hsum_now is None or hsum_now != hsum_done:
                need = True
        if file_sig(DB, DB + ".wal") != dsig:    # changed by another process (a check), or the first look
            need = True
        p = file_sig(PRICES_CSV, MODEL_NAMES_CSV)
        if p != psig:                            # prices.csv or model_names.csv edited: put them in at once
            psig, need = p, True
        fresh = False
        if need:
            stats["refreshes"] += 1
            try:
                if hsum_now is None and SOURCES["hermes"]:
                    hsum_now = hermes_rows_sum()
                good, err = cycle(first)
                fresh, hsum_done = True, hsum_now
                need = err is not None           # Hermes not read: try again at the next look
            except MeterError as e:
                err = str(e)                     # try again at the next look
            except OSError as e:
                err = "%s: %s" % (type(e).__name__, e)
            first = False
            dsig = file_sig(DB, DB + ".wal")     # this process's own writes are not a change by another
        LIMITS.start()                           # at most every LIMITS_EVERY seconds, in its own thread
        d = line(good or EMPTY, n, err is None, err)
        if good and not fresh:
            d["hours_left"] = hours_left_at(good["week_end"], n)   # in Python: no duckdb start
        key = json.dumps(dict({k: v for k, v in d.items() if k not in SKIP},
                              claude_limits=dict(d["claude_limits"], age_minutes=None)), sort_keys=True)
        if key != last_key or time.time() - last_print >= 60:
            emit(d)
            last_key, last_print = key, time.time()
        if os.getppid() != ppid:
            sys.exit(0)                          # the process that started this one is gone
        time.sleep(interval)


try:
    if args.watch:
        run_watch(max(args.interval, 0.2))
    elif args.status:
        run_status()
    elif args.cutoff:
        check(args.cutoff)
    elif args.refresh or args.rebuild:
        refresh(rebuild=args.rebuild)
    else:
        refresh_retry()
        check(None)
except MeterError as e:
    sys.exit(str(e))
except KeyboardInterrupt:
    sys.exit(130 if not args.watch else 0)
