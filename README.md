# claude-meter

## 1. What it is

claude-meter is an item in the Mac menu bar that shows what your use of Claude Code and Hermes Agent this week would cost at API prices.
It counts up like the price counter on a fuel pump: when a response finishes, the figure rolls up from the old amount to the new one in about one second.
It reads only files on your own Mac and works out the dollars itself, from a price list you keep.
There is also a version for Linux (Xubuntu), text only, without the digit wheels: see section 12.

It has two looks, chosen in the dropdown. The digit wheels look draws the figure as wheels that roll upward (this picture shows a made-up figure):

![The digit wheels look showing $066.33](docs/wheels-made-up-066.33.png)

The text look, and the dropdown, look like this (all figures made up):

```
 menu bar:   ... $120.00   [battery] [Wi-Fi] ...

 dropdown:   Today $20.00
             This week $120.00 (since Fri 01 Jan 06:00)
             Hours left in the week: 100
             Claude Code $80.00
             Hermes $40.00
             Main sessions $60.00
             Subagents $60.00
             ---
             Week 43% · resets Thu 06:00  >   (Claude subscription limits, section 3; a submenu)
                 Claude limit, session (5 hours): 16% used, resets Thu 01:20
                 Claude limit, week, all models: 43% used, resets Thu 06:00
                 Claude limit, week, Fable: 19% used, resets Thu 06:00
             ---
             By model  >           (opens a submenu with these lines)
                 Claude Code, subagents, claude-opus-5-5: $50.00
                 Claude Code, main, claude-fable-5-2: $30.00
                 Hermes, main, claude-fable-5-2: $30.00
                 Hermes, subagents, claude-opus-5-5: $10.00
             ---
             Input $1.00
             Cache write $50.00
             Cache read $30.00
             Output $39.00
             ---
             Prices read on 2027-01-01
             Hermes cache writes: Claude models at the 1 hour price, OpenAI models at the 30 minute price
             Last check: Fri 01 Jan 12:00, $100.00, agrees
             Look: digit wheels    (the look in use has a tick)
             Look: text
             Count Claude Code     (ticked while counted)
             Count Hermes          (ticked while counted)
             Check now
```

## 2. What it counts and what it does not

**The figure is an estimate of what the same usage would cost at API prices. It is not a bill.** If you use a subscription, you do not pay this amount.

It counts two sources, and nothing else. Each can be switched off (section 5):

- **Claude Code.** The transcripts under `~/.claude/projects` (every `.jsonl` file below it). Each response is counted once, by its message id. When the same message id appears on several lines, the line with the most output tokens is used. Files under a `subagents/` folder count as subagents; all others as main sessions. Tokens are never estimated from text length: only the token counts written in the transcripts are used.
- **Hermes Agent.** The tables `sessions` and `session_model_usage` in `~/.hermes/state.db`, and the same two tables in each Hermes profile database (`~/.hermes/profiles/<name>/state.db`; setting `hermes_profiles`). Hermes keeps running totals per session and model. The meter remembers the last totals it saw and books each increase. A session whose `sessions.source` is `subagent` counts as subagents.

The week runs from **Friday 06:00 to the next Friday 06:00, local time**.

Prices come only from the file `prices.csv` (see section 6). The meter never looks a price up.

Assumptions, which make parts of the figure an estimate:

- Hermes records cache writes as one number, without the split into 5 minute and 1 hour writes. For Claude models the meter prices all Hermes cache writes at the 1 hour price (the longer, higher one). The dropdown says so.
- For the OpenAI models in `prices.csv`, both cache write columns hold the 30 minute price, so Hermes cache writes for them are priced at the 30 minute price.
- Model names with a long context mark, such as `claude-opus-5-5[1m]`, are priced as the base model (`claude-opus-5-5`). This is set in `model_names.csv`; `prices.csv` has no separate row for them.
- Hermes does not record the time of each request. An increase is booked in the hour of the session's latest request (`last_seen` in `state.db`). When the stretch it covers crosses an hour boundary, it is marked approximate.
- Thinking tokens are priced as output tokens.
- In a Claude Code transcript line without the 5 minute / 1 hour split, the whole cache write is priced as a 5 minute write.

It does not count:

- Chats on claude.ai, and use on other computers.
- Requests Claude Code does not write to its transcripts.
- Claude Code transcripts deleted, or Hermes sessions removed, before the meter saw them. While the meter runs, this does not happen.
- Hermes usage whose last request was more than about 7 days before the meter first saw it. Its totals are stored, but not booked.

The counter moves once per finished response, not per token: neither source records anything while a response is still being written.

## 3. Privacy

- It reads two local sources and changes neither. The transcripts are opened for reading only. `state.db` and each profile's `state.db` are opened in SQLite's read-only mode (`mode=ro`).
- The counting makes no network requests and sends nothing anywhere. All its results stay in `usage.duckdb` in the project folder. The one thing that causes a request is the line with the Claude subscription limits, described next; `"claude_limits": false` in `settings.json` switches it off.
- The Linux front end (`linux/claude-meter-linux.py`) and the Linux install check (`linux/install_linux.sh`) make no network request either. The status file of the background counter, `status.json`, stays in the project folder.
- SwiftBar, the menu bar app that shows the item, is a separate program with its own updater. That updater is SwiftBar's, not part of this project.
- One detail: when SQLite reads `state.db` in read-only mode while Hermes is writing to it, it opens the helper files `state.db-shm` and `state.db-wal` for reading and writing. That is how SQLite reads a database in write-ahead mode. The data file itself is opened read-only.

**The Claude subscription limits** (`Week 43% · resets Thu 06:00` and its submenu) are the numbers of Claude Code's own `/usage` screen: percent used and reset time of the 5 hour session, of the week, and of a week per model where there is one. They are separate from the dollar figures, and their week is Anthropic's, not the meter's.

- Where they come from: first the copy Claude Code keeps in `~/.claude.json` (key `cachedUsageUtilization`), when it is less than 5 minutes old. Otherwise the meter starts the installed program `claude` without a prompt and asks it for its usage (the control request `get_usage`).
- What is sent: Claude Code then makes its own usage request to Anthropic, with the login it already has, the same as when you open `/usage`. The meter opens no connection itself, never reads the login, and sends no prompt, transcript, figure or project name. No message goes to a model.
- How often: at most once every 5 minutes for all running parts of the meter together, also after a failure. With `--db` on another database it never asks.
- What is kept: percent, name and reset time of each limit, two times and the last error, in `usage_limits.json` in the project folder. Claude Code may renew its own copy in `~/.claude.json` when asked.
- When it fails, the last good values stay, with their age once they are 10 minutes old and the reason in the submenu. With no values there is one grey line with the reason. The dollar figures do not wait for it.
- `get_usage` is not a documented command of Claude Code, so a later version may change it.

## 4. Requirements and install (macOS)

On Linux, read section 12 instead.

You need:

- **Apple's command line developer tools**, which bring `/usr/bin/python3` (`xcode-select --install`). The plugin's first line is `#!/usr/bin/python3`, because SwiftBar does not load your shell's `PATH`. The plugin starts `usage_check.py` and "Check now" with the same Python.
- **Python 3.8 or newer.** Only the standard library is used. The public tests passed with Python 3.8.5, 3.9.6 (Apple's `/usr/bin/python3`), 3.12 and 3.14. Older versions were not tried.
- **The DuckDB command line program**, `duckdb`, from duckdb.org. Tested with version 2.0.1. It needs DuckDB's built-in time zone support, because "now" is DuckDB's local time.
- **SwiftBar**, a free menu bar app that runs scripts ("plugins") and shows their output (`brew install --cask swiftbar`).
- Claude Code, Hermes Agent, or both. A source that is not on this Mac counts as zero.

Install:

1. Clone the repository anywhere, for example to `~/claude-meter`, and go into its folder.
2. Run `./install.sh`. It installs nothing, needs no administrator password, changes nothing outside the project folder, and can be run again. It checks macOS, Python, `duckdb` and SwiftBar (and prints what to install when one is missing), makes the plugin executable, creates `settings.json` from `settings.example.json` when it is missing, counts once and prints this week's figure (the first run reads the transcripts of the last 7 days into `usage.duckdb`), then prints the three steps below with the full path of the plugin folder. When SwiftBar is installed and you answer `y`, it sets SwiftBar's plugin folder for you (`defaults write com.ameba.SwiftBar PluginDirectory ...`).
3. Three steps by hand:
   1. Open SwiftBar.
   2. When it asks for a Plugin Folder, choose the `plugin/` folder of this project (later: SwiftBar's settings).
   3. Hold Cmd and drag the item in the menu bar to where you want it, for example next to the battery icon. macOS remembers the place.

If you want it after every restart, switch on SwiftBar's start at login. Keep `plugin/` directly inside the project folder: the plugin looks for `usage_check.py` one folder above its own.

**Where `duckdb` is looked for**, in this order: `duckdb_path` in `settings.json`, else the environment variable `CLAUDE_METER_DUCKDB`; then `~/.local/bin/duckdb`, `~/.duckdb/cli/latest/duckdb`, `/opt/homebrew/bin/duckdb`, `/usr/local/bin/duckdb`; then the `PATH`. When none is found, the counter stops with one line that says so, and the dropdown shows it as a "Meter problem".

**The settings file** is `settings.json` in the project folder. Each user has his own; the repository ships `settings.example.json`, which `install.sh` copies.

| Key | Default | Meaning |
|---|---|---|
| `look` | `"wheels"` | `"wheels"` (digit wheels) or `"text"`; also set by the dropdown lines "Look: ..." |
| `interval` | `1.5` | Seconds between two looks at the sources (lowest 0.2) |
| `sources` | `{"claude_code": true, "hermes": true}` | Which sources are counted; also set by "Count Claude Code" and "Count Hermes". Only `false` switches a source off |
| `claude_code_folder` | `"~/.claude/projects"` | Where the Claude Code transcripts are |
| `hermes_db` | `"~/.hermes/state.db"` | Where the main Hermes database is |
| `hermes_profiles` | `true` | Also count every Hermes profile database, `profiles/<name>/state.db` in the folder of `hermes_db`. Only `false` switches them off: they are then not read, and their past rows are left out of every total until it is `true` again |
| `claude_limits` | `true` | Show the Claude subscription limits (section 3). Only `false` switches them off: then nothing is asked |
| `duckdb_path` | `""` (search as above) | The `duckdb` program to use |

A missing key means its default. The plugin reads `look` and `interval`; `usage_check.py` reads the others itself (another file: `--settings PATH` or `CLAUDE_METER_SETTINGS`). The command line options `--root` and `--hermes-db` win over the file.

## 5. Daily use

The menu bar shows this week's dollars, for example `$120.00`.

- A `+` after the figure (`$120.00+`) means a model in use has no price, so the true total is higher.
- A warning sign before the figure means the counter has a problem; the figure shown is the last good one. The first dropdown line, in red, says what is wrong.

The dropdown lines, from the top:

- **Today**: dollars since local midnight (within this week).
- **This week**: dollars since the last Friday 06:00.
- **Hours left in the week**: until the next Friday 06:00.
- **Claude Code**, **Hermes**: the week split by source. A source switched off has no line; a source that is on but not on this Mac shows "Claude Code: not found on this Mac" or "Hermes: not found on this Mac". With both switched off, the figure is $0.00 and the first line says no source is switched on.
- **Main sessions**, **Subagents**: the week split by side.
- **By model**: opens a submenu with one line per source, side and model. "Not counted" lines name models switched off in `prices.csv`.
- **Input**, **Cache write**, **Cache read**, **Output**: the week split by token kind.
- **Models without a price**, **Total incomplete**: shown when a model has no price.
- **Prices read on**: the oldest `read_on` date in `prices.csv`.
- The note on Hermes cache writes.
- **Last check**: time, week total and result of the latest stored check.
- **Look: digit wheels**, **Look: text**: switch the look; the tick marks the one in use. The figure as a picture of digit wheels that roll upward (20 pictures over about one second), or as text.
- **Count Claude Code**, **Count Hermes**: switch a source on or off (ticked while it is counted). The figure follows within a few seconds.
- **Check now**: refreshes and then stores a check (section 8). Its result is the next "Last check" line.

There is one plugin, `plugin/claude-meter.py`. A source switched off is not read at all and is left out of every total; its rows already stored stay in the database and count again when it is switched on, without a rebuild (section 8).

## 6. Prices

`prices.csv` has one row per model. Its columns:

| Column | Meaning |
|---|---|
| `price_key` | The model name, as written in the Claude Code transcripts, or the name `model_names.csv` maps a Hermes model to |
| `usd_input` | Dollars per million fresh input tokens |
| `usd_write_5m` | Dollars per million tokens written to the 5 minute cache |
| `usd_write_1h` | Dollars per million tokens written to the 1 hour cache (used for all Hermes cache writes) |
| `usd_cache_read` | Dollars per million tokens read from the cache |
| `usd_output` | Dollars per million output tokens |
| `counted` | `yes` or `no`; empty means `yes` |
| `read_on` | The date you read the prices, `YYYY-MM-DD` |
| `source` | The page you read them from |

- **Leaving a model out.** Set `counted` to `no`. The model is still read and stored, but it is left out of the menu bar figure and every total. The dropdown shows it on a "Not counted" line in the "By model" submenu. Any other value than `yes`, `no` or empty stops the refresh with an error, and nothing is written.
- **Claude Haiku above 100,000 tokens.** A Claude Code response of `claude-haiku-5-5` whose input, cache writes and cache reads add up to more than 100,000 tokens is priced with the row `claude-haiku-5-5:over100k`. That row must have the same `counted` value as `claude-haiku-5-5`. (Hermes keeps no per-response data, so this cannot be applied to Hermes.)
- **`model_names.csv`** maps Hermes model names to a `price_key`. Columns: `hermes_model`, `price_key`, `note`. Hermes uses short names (such as `fable`) and long context names (such as `claude-opus-5-5[1m]`). A Hermes name with no row is shown as it is, with no dollars.
- **A model with no price.** Its tokens are counted, its dollars stay empty. The menu bar figure gets a `+`, the dropdown shows "Total incomplete: no price for NAME" in orange, and the model's line says "no price".
- **Old prices.** When the oldest `read_on` date is more than 30 days ago, the "Prices read on" line turns orange and adds "(N days ago, check them)".
- **When a change takes effect.** A change of either file is picked up within a few seconds. The hours of the last 7 days are priced again; older hours keep the dollars they were stored with. A change of `counted` applies to every week.

Read prices only from the providers' own price pages, and write the date you read them in `read_on` and the page in `source`. Do not fill in prices from memory.

## 7. Commands

All commands run from the project folder. Commands that store a check should be tried on a copy of the database first (`--db`).

- `--refresh`: read what is new in both sources, update the hours, store no check.
  `python3 usage_check.py --refresh`
- `--status`: refresh once, print one line of JSON with this week's figures, exit. Exit code 1 on failure.
  `python3 usage_check.py --status`
- `--watch`: stay running; print the JSON line again whenever a figure changes, and at least once a minute. Stops on Ctrl-C, or when the program that started it is gone. This is what the plugin runs.
  `python3 usage_check.py --watch`
- `--interval SECONDS`: seconds between two looks in `--watch` (default 1.5, lowest 0.2).
  `python3 usage_check.py --watch --interval 0.5`
- A plain run: refresh, then store one check of this moment (section 8). This is what "Check now" runs.
  `python3 usage_check.py`
- `--cutoff TIME`: store a check as of a past local time, in ISO format. It does not refresh first.
  `python3 usage_check.py --cutoff 2027-01-08T06:00:00`
- `--rebuild`: forget how far each transcript was read and which responses were seen, read every transcript of the last 7 days again, and rebuild those hours. It loses the Claude Code responses of the last 7 days whose transcript files are no longer on disk. Older hours and the Hermes ledger are not touched.
  `python3 usage_check.py --rebuild --db copy.duckdb`
- `--db PATH`: use another database instead of `usage.duckdb` (a new path creates a new database).
  `python3 usage_check.py --status --db copy.duckdb`
- `--root PATH`: read Claude Code transcripts from another folder instead of `~/.claude/projects`.
  `python3 usage_check.py --status --db test.duckdb --root test/transcripts`
- `--hermes-db PATH`: read another Hermes database instead of `~/.hermes/state.db`. Its `profiles/*/state.db` are read too, unless `hermes_profiles` is `false`.
  `python3 usage_check.py --status --db test.duckdb --hermes-db test/state.db`
- `--prices PATH`: use another prices file instead of `prices.csv`.
  `python3 usage_check.py --status --db test.duckdb --prices test/prices.csv`
- `--model-names PATH`: use another model names file instead of `model_names.csv`.
  `python3 usage_check.py --status --db test.duckdb --model-names test/model_names.csv`
- `--settings PATH`: use another settings file instead of `settings.json` (also the environment variable `CLAUDE_METER_SETTINGS`).
  `python3 usage_check.py --status --db test.duckdb --settings test/settings.json`

The plugin passes the same settings on from environment variables: `CLAUDE_METER_DB`, `CLAUDE_METER_ROOT`, `CLAUDE_METER_HERMES_DB`, `CLAUDE_METER_INTERVAL`, `CLAUDE_METER_PRICES`, `CLAUDE_METER_MODEL_NAMES`, `CLAUDE_METER_SETTINGS`. The dropdown's switches are also commands: `plugin/claude-meter.py --set-look text` (or `wheels`) and `plugin/claude-meter.py --set-source hermes off` (`claude_code` or `hermes`, `on` or `off`). They rewrite the settings file and keep its other keys.

Example output of a plain run (figures made up):

```
refresh: nothing new (60 files, 400 Hermes rows checked) in 0.15 s
check 1 as of 2027-01-01 12:00:00: week from 2027-01-01 06:00
  claude code $80.00, hermes $20.00, total for the week so far $100.00
  models without a price this week: none
  agrees with hours: claude code 2027-01-01 06:00 to 2027-01-01 12:00 (whole hours): this check 500 responses $80.000000, hours 500 responses $80.000000
```

## 8. How it works

**Layers.** All counting is in `usage_check.py`, which reads the sources and paths in `settings.json` itself. The plugin in `plugin/` counts nothing, opens no database and reads no transcript: it starts `usage_check.py --watch` as a child process and turns its JSON lines into a menu. If the child stops, the plugin starts it again after 5 seconds.

**The JSON line** of `--status` and `--watch` (figures made up; dollar fields are not rounded in the real output):

```json
{"time": "2027-01-01T12:00:00", "week_start": "2027-01-01 06:00:00", "week_end": "2027-01-08 06:00:00",
 "hours_left": 162.0, "usd": 100.0, "usd_today": 100.0, "usd_claude_code": 80.0, "usd_hermes": 20.0,
 "usd_main": 80.0, "usd_subagents": 20.0, "usd_input": 1.0, "usd_cache_write": 50.0, "usd_cache_read": 20.0,
 "usd_output": 29.0, "responses": 600, "approximate": false, "last_hour": "2027-01-01 11:00:00",
 "by_model": [{"source": "claude_code", "side": "main", "model": "claude-opus-5-5", "responses": 500, "usd": 80.0},
              {"source": "hermes", "side": "subagent", "model": "claude-fable-5-2", "responses": 90, "usd": 20.0},
              {"source": "hermes", "side": "main", "model": "some-new-model", "responses": 10, "usd": null}],
 "unpriced": ["some-new-model"], "incomplete": true, "not_counted": [], "usd_not_counted": 0.0,
 "prices_read_on": "2027-01-01", "prices_age_days": 0, "prices_old": false,
 "hermes_cache_write_note": "Hermes cache writes: Claude models at the 1 hour price, OpenAI models at the 30 minute price",
 "last_check": {"check_id": 1, "cutoff_at": "2027-01-01 11:30:00", "usd_week": 90.0, "agrees_with_hours": true},
 "ok": true, "error": null,
 "sources": {"claude_code": {"on": true, "found": true}, "hermes": {"on": true, "found": true}},
 "claude_limits": {"on": true, "read_at": "2027-01-01 11:58:00", "age_minutes": 2, "error": null,
   "rows": [{"kind": "weekly_all", "name": "week, all models", "percent": 43, "resets_at": "2027-01-07 06:00:00", "passed": false}]}}
```

| Field | Meaning |
|---|---|
| `time` | Local time of this line |
| `week_start`, `week_end` | This week: Friday 06:00 to the next Friday 06:00, local time |
| `hours_left` | Real hours until `week_end` (167 or 169 in a week with a clock change) |
| `usd` | This week's dollars, counted models only. The menu bar figure |
| `usd_today` | Dollars since local midnight, within this week |
| `usd_claude_code`, `usd_hermes` | The week split by source |
| `usd_main`, `usd_subagents` | The week split by side |
| `usd_input`, `usd_cache_write`, `usd_cache_read`, `usd_output` | The week split by token kind |
| `responses` | Counted responses this week (for Hermes: requests) |
| `approximate` | True when some Hermes usage this week has an approximate hour |
| `last_hour` | The latest hour with usage this week, or `null` |
| `by_model` | One entry per source, side and model, counted models only; `usd` is `null` without a price |
| `unpriced` | Counted models in use that have no price |
| `incomplete` | True when `unpriced` is not empty: the total is too low |
| `not_counted` | Entries like `by_model` for models with `counted` = `no` |
| `usd_not_counted` | Their dollars this week |
| `prices_read_on` | The oldest `read_on` date in the prices |
| `prices_age_days` | Days since that date |
| `prices_old` | True when that is more than 30 days |
| `hermes_cache_write_note` | The fixed text about Hermes cache writes |
| `last_check` | The latest stored check (`check_id`, `cutoff_at`, `usd_week`, `agrees_with_hours`), or `null` |
| `ok` | False when the refresh or the reading failed |
| `error` | The reason when something failed, else `null` |
| `sources` | Per source: `on` (switched on in `settings.json`) and `found` (its folder or file exists on this Mac). A source switched off has `null` in its `usd_` field |
| `claude_limits` | The Claude subscription limits (section 3): `on`, `read_at`, `age_minutes`, `error` (why the last try failed) and `rows`. `passed` is true when that limit was reset after the values were read |

When nothing could be read, every figure field is `null`, `ok` is `false`, and `error` says why. When Hermes alone could not be read, the figures are there, `ok` is `false`, and `error` starts with "Hermes not read".

**The database**, `usage.duckdb`. `usage_check.py` creates every table and view itself.

| Name | Kind | What it holds |
|---|---|---|
| `hours` | table | One row per source, local hour, side and model: responses, five token counts, dollars by kind, total dollars, `approximate` |
| `seen_responses` | table | The Claude Code responses of the last 7 to 8 days, one row per message id |
| `transcript_files` | table | For each transcript file: how many bytes were read, its inode, size, change time and a hash of its first 4096 bytes |
| `hermes_sessions` | table | The last Hermes totals seen, per session, model, billing provider, base address, billing mode and task |
| `hermes_increases` | table | The ledger: every Hermes increase booked, with its hour. Never pruned |
| `prices` | table | A copy of `prices.csv`, renewed when `prices.csv` or `model_names.csv` changes |
| `week_notes` | table | Weeks marked incomplete. The first refresh of a new database notes when counting started on this install (nothing before it is read) and so marks that week incomplete |
| `source_switches` | table | Sources switched off in `settings.json` (`counted` false); rewritten by a refresh when the settings change |
| `checks` | table | One row per stored check |
| `check_rows` | table | The rows of each check, per week, day, source, side and model |
| `hours_flagged` | view | `hours` with the `counted` flag from `prices`, without the rows of a switched off source |
| `days` | view | `hours` summed per day |
| `weeks_by_model` | view | `hours` summed per Friday 06:00 week, source, side and model |
| `weeks` | view | One row per week, with `state` (running, incomplete or complete) and the splits |
| `current_week` | view | Always one row: this week's figures |
| `current_week_by_model` | view | This week per source, side and model |

**How a refresh stays cheap.**

- Hours from local midnight 7 days ago onward (the "window") are recomputed on every refresh. Older hours are frozen, so a week stays in the database after Claude Code deletes its old transcripts.
- For each transcript, `transcript_files` keeps how far it was read. A refresh reads only the complete lines added since. A file that shrank or was replaced is read again from the start. Files last changed before the window are skipped.
- In `--watch`, the program only looks at file sizes and change times between refreshes (for the transcripts, `state.db` and `state.db-wal`, the database, `prices.csv` and `model_names.csv`). For Hermes it also compares a checksum of the rows it reads, because Hermes writes its database for many reasons. A refresh runs only when something changed.
- Everything a refresh writes (read positions, seen responses, Hermes totals and ledger, hours) is written in one DuckDB transaction. If it fails, nothing is written.
- A refresh with nothing new took about 0.2 seconds in a test.

**How a source is switched off.** Like the `counted` flag of `prices`, the switch is applied when the views are read, not when rows are stored. `hours` keeps the rows of every source. The view `hours_flagged` leaves out the rows of a source that has a row with `counted` false in `source_switches`, and every total (`days`, `weeks`, `weeks_by_model`, `current_week`) is built on it. Switching a source off or on changes only `source_switches` (rewritten by the next refresh); the figures follow without a recount. While a source is off it is not read, so when it is switched on again its usage of that time is caught up only as far back as the 7 day window reaches.

**What a check is.** A check is an audit of the running counter, written only by "Check now", a plain run or `--cutoff`. It recounts the Claude Code transcripts in full, on its own, without using `hours`. It takes Hermes from the ledger `hermes_increases`, because Hermes keeps only running totals and cannot be recounted for a past moment. It stores one row in `checks` and its detail in `check_rows`. Then it compares its own Claude Code count with `hours` over whole hours from the week's start, and prints "agrees with hours" or "DOES NOT AGREE with hours". A check covers only the sources that are switched on, and stores which in `checks.source` (`both`, `claude_code`, `hermes` or `none`). A refresh never writes to `checks`.

## 9. Building on top

**Another front end.** Start `usage_check.py --watch` and read its standard output: one JSON object per line (section 8). This example prints the week's dollars each time they change:

```python
#!/usr/bin/env python3
"""Print this week's dollars each time the counter reports a change."""
import json, subprocess, sys

SCRIPT = "usage_check.py"            # path to usage_check.py
extra = sys.argv[1:]                 # for example: --db a-copy.duckdb

counter = subprocess.Popen([sys.executable, SCRIPT, "--watch"] + extra, stdout=subprocess.PIPE, text=True)
for line in counter.stdout:          # one JSON object per line
    d = json.loads(line)
    if not d["ok"]:
        print("problem:", d["error"])
    else:
        mark = "+" if d["incomplete"] else ""
        print("this week: $%.2f%s (%d hours left)" % (d["usd"], mark, d["hours_left"]), flush=True)
```

Saved as `week_dollars.py` and run from the project folder with `python3 week_dollars.py --db copy.duckdb`, it prints lines like `this week: $100.00 (158 hours left)`. The `--watch` child stops by itself when your program exits. The Linux front end, `linux/claude-meter-linux.py` (section 12), is one more example; another idea is a small web page served on your own machine. Note that `"ok": false` can come with good figures when only Hermes failed.

**Another source of usage.** All of it is in `usage_check.py`:

- Reading: write a reader like `read_hermes()`, and a comparison like `hermes_changes()` if the source keeps running totals instead of single responses. Transcript-style sources follow the loop in `refresh()` and `parse_usage()`.
- Storing: `refresh()` writes everything in one SQL transaction. Add the new rows to `hours` with a new `source` value (now `claude_code` and `hermes`, the constants `SOURCE` and `HSOURCE`). Add tables to `HOURS_SCHEMA` if the source needs memory between refreshes.
- Totals: the views in `VIEWS_BODY` (`weeks`, `current_week`) have one column per source (`usd_claude_code`, `usd_hermes`); the total `usd` already includes every source. A new per-source column also needs `status()`, the `EMPTY` list, the `sources` setting, and the dropdown lines in the plugin.
- Watching: `run_watch()` refreshes only when it sees a change. Add a look at the new source (as `file_sig()` for `state.db`), or its new usage waits for another change.
- Checks: `check()` would need to take the new source into account too.
- Keep the rules in section 13: read-only, no network requests of its own.

**Another model.** Add a row to `prices.csv` with the prices from the provider's page and the date. For a Hermes model, also add a row to `model_names.csv` that maps Hermes's name to the `price_key`. No code change is needed.

## 10. Tests

Run from the project folder:

```
python3 tests/test_public.py
```

It needs nothing outside the repository except Python and `duckdb`, and opens nothing in `~/.claude` or `~/.hermes`. It builds made-up home folders from `tests/fixture/`: transcripts with made-up message ids and tokens (main and subagent files, a repeated message id, usage on both sides of a Friday 06:00), a small Hermes database written by `tests/fixture/build_fixture.py`, and made-up prices. It works in `test_tmp/public` and removes that folder when every test passes. The hand sums are written at the top of `tests/fixture/build_fixture.py`.

It covers: totals equal tokens times prices by hand; each response counted once; a second refresh changes nothing; the Friday 06:00 boundary; Hermes increases; a model with `counted` = `no`; a model without a price; each source switched off and on; a source not installed; a check agrees with the counter; the plugin prints a valid menu in both looks. It prints PASS or FAIL per line and exits with code 0 when all pass (about one minute).

The Linux part has its own test:

```
python3 tests/test_linux.py
```

Part A: the counter `usage_check.py` (no macOS-only module or command; `duckdb` found at `~/.duckdb/cli/latest/duckdb`; the fixture figures equal the sums by hand under every Python found; time zones; locales). Part B: the terminal commands `status`, `watch` and `set-source`. Part C: `serve`, `genmon`, `count-once` and `print-unit`. Part D: the install check (`install.sh` and `linux/install_linux.sh`) with made-up programs standing in for Linux's (`uname`, `dpkg-query`, `systemctl`, `xfce4-panel` and others), and the output of `install.sh` on macOS unchanged. Part E: this README against the programs (section numbers, commands and options, the lines the installer prints, the places searched for `duckdb`, environment variables, exit codes).
Name parts to run only those: `python3 tests/test_linux.py C D`. It works in `test_tmp/linux`, one folder per part, removed when the part passes, and opens nothing in `~/.claude` or `~/.hermes`.
It has been run on macOS only, never on Linux (section 11). A run of all parts took 68 seconds on a Mac, 226 checks (2026-12-19).

## 11. Known limits and to do

- **The Linux part has not been run on real Linux yet.** As of 2026-12-19 it was tested only on a Mac, with made-up programs (`uname`, `dpkg-query`, `systemctl`, `xfce4-panel`, `xfce4-terminal`) standing in for Linux's and a made-up home folder. So these are not confirmed: what the real `dpkg-query` answers for `xfce4-genmon-plugin`; that the real panel plugin shows the output and the tooltip as expected and splits the Command and the click command as expected (the version Ubuntu ships may be older than the source that was read); the names Generic Monitor, Label and Period in the panel's windows; that systemd starts the unit and keeps it running with lingering; that the `duckdb` program for Linux has the time zone part built in.
- **A Hermes profile found for the first time** (a new profile, or the first run of this version): as at the first read of the main database, only its sessions last used since local midnight 7 days before today (the window that is recomputed) are booked, each in the hour of its last request (marked approximate when that stretch crosses an hour); older sessions are only remembered, so their past usage is not counted. A profile's rows are stored under the session id `<profile>/<session id>`, so two profiles with the same session id stay apart. A profile database that cannot be read is skipped and named once (in the output of a plain run, in `hermes_profiles.not_read` of `--status`); the rest is still counted.
- **No digit wheels on Linux.** The terminal and the panel item show the figure as text.
- **One meter per machine.** Each computer counts and shows only its own usage (section 12). One figure across machines is not built.
- **The digit wheels picture's size cannot be adjusted yet.** Its size in the menu bar relies on the picture being marked as double resolution, which SwiftBar's documentation does not promise.
- **No DeepSeek prices** in `prices.csv` yet. DeepSeek usage, if any, is counted without dollars.
- **A real change of week at Friday 06:00 has not been watched yet.** It was tested with a pretend time only.
- **`state.db-shm` and `state.db-wal`** are opened in read and write mode while `state.db` is read (section 3).
- **Clock changes.** At the autumn clock change, the two 02:00 hours fall into one row.
- **A crash in the middle of a refresh** was tested only with a killed refresh in a test; it relies on the one database transaction.
- **The first week is incomplete.** The first run reads only the last 7 days, so the week it starts in is marked incomplete.
- **Sliding digits** in the text look are not built; the digit wheels look rolls instead.

## 12. Linux (Xubuntu)

The Linux part has not been run on real Linux yet: it was tested only on a Mac, with made-up programs standing in for Linux's (section 11).

**What you get.** The same counting and the same figures: `usage_check.py` counts, and the text comes from the Mac plugin, with "on this Mac" read as "on this computer".
A terminal command, `linux/claude-meter-linux.py`, that shows the week figure and its details, once or as a line that stays and updates.
An item in the Xfce panel, through the Generic Monitor plugin: text only. It shows the week figure; its tooltip shows the details. With `xfce4-terminal` on the `PATH`, a click on it opens a terminal window that shows `status` and stays open.
A background counter that runs as a service of your user, also with nobody logged in. This is what counts an agent that runs all day on a machine without a screen.
Not on Linux: the digit wheels look, and the dropdown's clickable lines. To switch a source, use `set-source` (below). Instead of "Check now", run `usage_check.py` without options (section 7).

**What you need:**

- **python3, 3.8 or newer.** Only the standard library is used. When it is missing, the installer prints `sudo apt install python3`.
- **The DuckDB command line program**, `duckdb`. duckdb.org gives this install line: `curl https://install.duckdb.org | bash`. It downloads a script from duckdb.org and runs it: this is the one download, made by you, not by the meter. The script puts the program at `~/.duckdb/cli/<version>/duckdb`, links `~/.duckdb/cli/latest` to it, and links `~/.local/bin/duckdb` only when `~/.local/bin` already exists. The meter looks at both places (section 4). The other way: put the `duckdb` program at `~/.local/bin/duckdb` yourself. The meter was tested with version 2.0.1, on macOS only.
- **For the panel item:** the Xfce panel and the package `xfce4-genmon-plugin`. The package `xubuntu-desktop` of Ubuntu 26.04 neither depends on it nor recommends it (packages.ubuntu.com), so a Xubuntu install may not have it. Install it with `sudo apt install xfce4-genmon-plugin`.
- **For the background counter:** systemd's `systemctl` and `loginctl`.
- Claude Code, Hermes Agent, or both. A source that is not on this computer counts as zero.

**Install:**

1. Clone the repository anywhere, for example to `/home/you/claude-meter`, and go into its folder.
2. Run `./install.sh`. On Linux it hands over at once to `linux/install_linux.sh`. It installs nothing, calls no `sudo`, makes no network request and starts no service. It writes only `settings.json` (created from `settings.example.json` when missing, an existing one is kept) and, through the first count, `usage.duckdb`. It changes no file mode: every line it prints to run the program starts with the full path of `python3`. It can be run again. It prints the system's name, then checks Python, `duckdb`, the two sources, the Xfce panel, the Generic Monitor plugin (asked of `dpkg-query`, which only reads) and `systemctl` (only looked up, never started). It counts once and prints this week's figure, then the steps left by hand. Exit code 1 when Python 3.8 or newer or `duckdb` is missing, or the first count did not run; a missing source, panel, plugin or `systemctl` only prints a note.
3. The steps by hand. The installer prints them with your own folder and Python filled in; here they are with the folder `/home/you/claude-meter` and the Python `/usr/bin/python3`.

In a terminal: the week figure and its details, or a line that stays and updates (Ctrl-C stops it):

```
/usr/bin/python3 /home/you/claude-meter/linux/claude-meter-linux.py status
/usr/bin/python3 /home/you/claude-meter/linux/claude-meter-linux.py watch
```

The background counter: run these five lines, one after the other:

```
mkdir -p ~/.config/systemd/user
/usr/bin/python3 /home/you/claude-meter/linux/claude-meter-linux.py print-unit > ~/.config/systemd/user/claude-meter.service
systemctl --user daemon-reload
systemctl --user enable --now claude-meter.service
loginctl enable-linger
```

To look at it:

```
systemctl --user status claude-meter.service
```

The panel item: right-click the panel, Panel, Add New Items, choose Generic Monitor, Add. Right-click the new item, Properties; put this into the Command field:

```
/usr/bin/python3 /home/you/claude-meter/linux/claude-meter-linux.py genmon
```

Switch the Label off; set the Period to 5 seconds.
Without `systemctl`, the installer prints instead a line that starts the background counter by hand (it stops when the computer restarts): `nohup /usr/bin/python3 /home/you/claude-meter/linux/claude-meter-linux.py serve >/dev/null 2>&1 &`.

**The background counter** is `claude-meter-linux.py serve`. It starts the one `usage_check.py --watch` and writes every figure to the status file, `status.json` in the project folder, always whole (first `status.json.tmp`, then a rename). Only one serve runs per status file: it holds `status.json.lock`, and a second one exits with code 1. When it is stopped, it removes the status file. When its counter exits by itself, it starts it again after 5 seconds. `print-unit` prints a systemd user unit that runs `serve` from this folder; the five lines above save it as `~/.config/systemd/user/claude-meter.service` and start it. `loginctl enable-linger` lets your user's services run from boot and after you log out, so it counts with nobody logged in. To stop it for good: `systemctl --user disable --now claude-meter.service`. After moving the project folder, stop it that way and run the five lines again: the unit holds the full paths.
Without the background counter, the panel item counts by itself: when the status file is missing or more than 30 seconds old, it starts one count in the background and shows the last figure meanwhile (`$-.--` before the first). It starts at most one count per 30 seconds, and never one while a background counter runs.

**The commands** of `linux/claude-meter-linux.py`. They can run from any folder; here from the project folder:

- `status`: count once and show the week figure, then the detail lines. `--short`: only the week figure, one line (for a shell prompt or another script). `--json`: the counter's JSON line, unchanged.
  `python3 linux/claude-meter-linux.py status --short`
- `watch`: stay running and show the week figure whenever it changes, one line rewritten in place in a terminal. Ctrl-C stops it.
  `python3 linux/claude-meter-linux.py watch`
- `set-source`: switch a source (`claude_code` or `hermes`) `on` or `off`. It rewrites the settings file and keeps its other keys.
  `python3 linux/claude-meter-linux.py set-source hermes off`
- `serve`: the background counter (above). SIGTERM, SIGINT and a hangup of its terminal stop it; started with `nohup`, a hangup does not.
  `python3 linux/claude-meter-linux.py serve`
- `genmon`: the text for the Generic Monitor plugin: reads the status file and returns at once. `--no-click`: no click command in the output.
  `python3 linux/claude-meter-linux.py genmon --no-click`
- `print-unit`: print a systemd user unit that runs `serve` from this folder. It writes no file and starts nothing. Only the options on its own command line go into the unit, not environment variables.
  `python3 linux/claude-meter-linux.py print-unit`

`count-once` is started by `genmon`; it is not for you to run.
Every command takes `--db`, `--root`, `--hermes-db`, `--prices`, `--model-names` and `--settings`, as `usage_check.py` does (section 7). `watch`, `serve` and `print-unit` also take `--interval`; `serve`, `genmon` and `print-unit` also take `--status-file`.
**Environment variables**, used when the option is not given (an option wins): `CLAUDE_METER_DB`, `CLAUDE_METER_ROOT`, `CLAUDE_METER_HERMES_DB`, `CLAUDE_METER_PRICES`, `CLAUDE_METER_MODEL_NAMES`, `CLAUDE_METER_SETTINGS`, `CLAUDE_METER_INTERVAL`, and `CLAUDE_METER_STATUS` for the status file. `CLAUDE_METER_DUCKDB` names the `duckdb` program (section 4).
**Exit codes**: 0 ok; 1 the counter reported a problem or did not run (the text is still printed), another serve already runs, or print-unit cannot write a path safely; 2 wrong usage; 130 Ctrl-C during `status`. `genmon` always exits 0: a problem is shown by the warning sign and the tooltip.

**Two machines.** Each machine counts only its own usage and shows only its own figure. One combined figure across machines is not built.

## 13. Contributing

- Never write to the two sources. `~/.claude` and `~/.hermes` are read-only; open `state.db` in read-only mode only.
- The meter opens no network connection and sends nothing about its user anywhere. The one request it causes is Claude Code's own usage request (section 3), at most once in 5 minutes; add no other.
- No prices from memory. Prices come only from `prices.csv`, read from the provider's own page, with the date and the page noted. A model without a price keeps empty dollars.
- Count each Claude Code response once, by message id. Never estimate tokens from text length.
- Tests run on copies and made-up data in a temporary folder, never on the real database or sources. Back up `usage.duckdb` before changing its tables.

## 14. License

MIT. See `LICENSE`.
