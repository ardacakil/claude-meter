#!/bin/bash
# claude-meter install check for Linux (Xubuntu: Ubuntu with the Xfce desktop). ./install.sh hands over to this
# file when `uname -s` prints Linux. It checks and prints; it installs nothing, needs no sudo, makes no network
# request and starts no service. It writes only inside this project folder: settings.json (created from
# settings.example.json when missing, an existing one is kept) and, through the first count, usage.duckdb.
# It changes no file mode: every printed command starts with the absolute path of python3.
# Every line the owner copies is printed alone, with an indent of four spaces (and nothing else is).
# Safe to run again. Exit code 1 when a required part (python3 3.8 or newer, the duckdb program) is missing or the
# count failed; the optional parts (the sources, the Xfce panel item, the background service) only print a note.
# CLAUDE_METER_OS_RELEASE names another file to read instead of /etc/os-release (for the tests).
set -u
HERE="$(cd "$(dirname "$0")/.." && pwd)"
cd "$HERE" || exit 1
PROBLEMS=0
say() { printf '%s\n' "$*"; }
cmd() { printf '    %s\n' "$*"; }
bad() { printf 'PROBLEM: %s\n' "$*"; PROBLEMS=$((PROBLEMS + 1)); }

# q WORD: the word as a shell (and the panel plugin, which splits its Command like a shell) reads it back
q() {
    case "$1" in
        "" | *[!A-Za-z0-9_@%+=:,./-]*) printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")" ;;
        *) printf '%s' "$1" ;;
    esac
}

# 0. the system
if [ "$(uname -s)" != "Linux" ]; then
    say "This is the Linux part of the install check, and this system is not Linux. Run ./install.sh instead."
    exit 1
fi
OS_RELEASE="${CLAUDE_METER_OS_RELEASE:-/etc/os-release}"
NAME=""
if [ -r "$OS_RELEASE" ]; then
    NAME="$(sed -n 's/^PRETTY_NAME=//p' "$OS_RELEASE" | head -n 1)"
    NAME="${NAME#\"}"; NAME="${NAME%\"}"; NAME="${NAME#\'}"; NAME="${NAME%\'}"
fi
say "${NAME:-Linux}"

# 1. python3, 3.8 or newer (required)
PY="$(command -v python3 2>/dev/null)"
case "$PY" in
    "") ;;
    /*) ;;
    *) PY="$(cd "$(dirname "$PY")" && pwd)/$(basename "$PY")" ;;
esac
if [ -z "$PY" ]; then
    bad "python3 was not found on PATH. Install it with this line, then run ./install.sh again:"
    cmd 'sudo apt install python3'
else
    V="$("$PY" -V 2>&1 | head -n 1)"
    V="${V#Python }"
    MAJOR="${V%%.*}"; REST="${V#*.}"; MINOR="${REST%%.*}"
    if [ "$MAJOR" = "3" ] && [ "${MINOR:-0}" -ge 8 ] 2>/dev/null; then
        say "Python $V at $PY"
    else
        bad "python3 at $PY is version '$V'; the meter needs Python 3.8 or newer"
        PY=""
    fi
fi
PYW="${PY:-python3}"                      # the Python in the printed lines
PROG="$HERE/linux/claude-meter-linux.py"

# 2. the settings file
if [ ! -f "$HERE/settings.json" ]; then
    cp "$HERE/settings.example.json" "$HERE/settings.json"
    say "created settings.json (look, interval, sources, paths: see README.md)"
else
    say "settings.json kept as it is"
fi

# what settings.json says (read with the found Python, as usage_check.py reads it); without Python the default
# places are checked
CC_DIR="$HOME/.claude/projects"; HE_DB="$HOME/.hermes/state.db"; CC_ON=on; HE_ON=on; DUCKDB_SET=""
READ_SETTINGS='import json, os, sys
try:
    with open(sys.argv[1], encoding="utf-8") as f:
        s = json.load(f)
    s = s if isinstance(s, dict) else {}
except Exception:
    s = {}
def path(key, default):
    v = s.get(key)
    return os.path.abspath(os.path.expanduser(v.strip() if isinstance(v, str) and v.strip() else default))
src = s.get("sources") if isinstance(s.get("sources"), dict) else {}
d = s.get("duckdb_path")
print(path("claude_code_folder", "~/.claude/projects"))
print(path("hermes_db", "~/.hermes/state.db"))
print("off" if src.get("claude_code") is False else "on")
print("off" if src.get("hermes") is False else "on")
print(os.path.expanduser(d.strip()) if isinstance(d, str) and d.strip() else "")
print("end")'
if [ -n "$PY" ]; then
    S="$("$PY" -c "$READ_SETTINGS" "$HERE/settings.json" 2>/dev/null)"
    if [ "$(printf '%s\n' "$S" | wc -l | tr -d ' ')" = "6" ] && [ "$(printf '%s\n' "$S" | sed -n 6p)" = "end" ]; then
        CC_DIR="$(printf '%s\n' "$S" | sed -n 1p)"; HE_DB="$(printf '%s\n' "$S" | sed -n 2p)"
        CC_ON="$(printf '%s\n' "$S" | sed -n 3p)"; HE_ON="$(printf '%s\n' "$S" | sed -n 4p)"
        DUCKDB_SET="$(printf '%s\n' "$S" | sed -n 5p)"
    fi
else
    say "(settings.json was not read without Python: the default places of the sources are checked)"
fi

# 3. duckdb (required), in the order usage_check.py searches: duckdb_path in settings.json, CLAUDE_METER_DUCKDB,
#    ~/.local/bin/duckdb, ~/.duckdb/cli/latest/duckdb (where DuckDB's install script puts it), /usr/local/bin/duckdb,
#    then PATH. A path given in settings.json or CLAUDE_METER_DUCKDB is used alone, as usage_check.py does.
DUCKDB=""; GIVEN=""; GIVEN_BY=""
if [ -n "$DUCKDB_SET" ]; then GIVEN="$DUCKDB_SET"; GIVEN_BY="duckdb_path in settings.json"
elif [ -n "${CLAUDE_METER_DUCKDB:-}" ]; then GIVEN="$CLAUDE_METER_DUCKDB"; GIVEN_BY="CLAUDE_METER_DUCKDB"
fi
if [ -n "$GIVEN" ]; then
    if [ -x "$GIVEN" ] && [ -f "$GIVEN" ]; then DUCKDB="$GIVEN"; fi
else
    for p in "$HOME/.local/bin/duckdb" "$HOME/.duckdb/cli/latest/duckdb" /usr/local/bin/duckdb \
             "$(command -v duckdb 2>/dev/null)"; do
        if [ -n "$p" ] && [ -x "$p" ] && [ -f "$p" ]; then DUCKDB="$p"; break; fi
    done
fi
if [ -n "$DUCKDB" ]; then
    DV="$("$DUCKDB" -no-agent --version 2>/dev/null || "$DUCKDB" --version 2>/dev/null)"
    say "duckdb ${DV:-(version not read)} at $DUCKDB"
elif [ -n "$GIVEN" ]; then
    bad "$GIVEN_BY names $GIVEN, which is not an executable file"
else
    bad "the DuckDB command line program was not found (looked at ~/.local/bin/duckdb, ~/.duckdb/cli/latest/duckdb, /usr/local/bin/duckdb and on PATH). Install it with:"
    if ! command -v curl >/dev/null 2>&1; then
        cmd 'sudo apt install curl'
    fi
    cmd 'curl https://install.duckdb.org | bash'
    say "  then run ./install.sh again."
fi

# 4. the sources (optional: a missing one counts as zero until it appears)
source_line() {   # name, on/off, kind (folder/file), path
    if [ "$2" = "off" ]; then
        say "$1: switched off in settings.json (not counted)"
    elif { [ "$3" = folder ] && [ -d "$4" ]; } || { [ "$3" = file ] && [ -f "$4" ]; }; then
        say "$1: found at $4"
    else
        say "$1: not found at $4 on this computer; it counts as zero until it appears"
    fi
}
source_line "Claude Code transcripts" "$CC_ON" folder "$CC_DIR"
source_line "Hermes database" "$HE_ON" file "$HE_DB"

# 5. the panel item (optional): the Xfce panel and the Generic Monitor plugin, looked up read-only
PANEL="$(command -v xfce4-panel 2>/dev/null)"
if [ -n "$PANEL" ]; then
    say "Xfce panel: found at $PANEL"
else
    say "Xfce panel: not found. The panel item needs the Xfce panel; the terminal command (step 1 below) works without it."
fi
GENMON=unknown
if command -v dpkg-query >/dev/null 2>&1; then
    if [ "$(dpkg-query -W -f='${Status}' xfce4-genmon-plugin 2>/dev/null)" = "install ok installed" ]; then
        GENMON=yes
        say "Generic Monitor panel plugin (package xfce4-genmon-plugin): installed"
    else
        GENMON=no
        say "Generic Monitor panel plugin (package xfce4-genmon-plugin): not installed (needed only for the panel item; the line is in step 3 below)"
    fi
else
    say "Generic Monitor panel plugin (package xfce4-genmon-plugin): could not be checked (dpkg-query was not found)"
fi

# 6. the background counter (optional): is there a systemctl? (only looked up, never started)
SYSTEMCTL="$(command -v systemctl 2>/dev/null)"
if [ -n "$SYSTEMCTL" ]; then
    say 'systemctl: found at '"$SYSTEMCTL"', so the background counter can run as a service of your user'
else
    say 'systemctl: not found, so the background counter cannot run as a service here (step 2 below starts it by hand)'
fi

# 7. count once and show the week (only with Python and duckdb)
if [ -n "$PY" ] && [ -n "$DUCKDB" ]; then
    OUT="$(env -u AI_AGENT "$PY" "$PROG" status --short </dev/null 2>&1)"
    CODE=$?
    FIG="$(printf '%s\n' "$OUT" | tail -n 1)"
    if [ "$CODE" -eq 0 ]; then
        say "This week so far (since Friday 06:00) at API prices: $FIG"
    else
        case "$FIG" in
            *'$'[0-9]*)
                say "This week so far: $FIG, with a problem (the status command in step 1 shows it):"
                printf '%s\n' "$OUT" | sed '$d' | sed 's/^/  /'
                ;;
            *) bad "the counter did not run (exit code $CODE): $(printf '%s' "$OUT" | tr '\n' ' ')" ;;
        esac
    fi
fi

# 8. what is left to do by hand
P="$(q "$PYW") $(q "$PROG")"
say ""
say "Steps left, by hand:"
say ""
say "1. In a terminal: the week figure and its details, or a line that stays and updates (Ctrl-C stops it):"
cmd "$P status"
cmd "$P watch"
say ""
case "$PYW$HERE" in
    *\"* | *\'* | *\\* | *\$*) UNIT_OK=no ;;
    *) UNIT_OK=yes ;;
esac
if [ -n "$SYSTEMCTL" ] && [ "$UNIT_OK" = yes ]; then
    say "2. The background counter: it counts all the time, also a 24-hour agent with nobody logged in."
    say "   Run these five lines, one after the other:"
    cmd 'mkdir -p ~/.config/systemd/user'
    cmd "$P print-unit > ~/.config/systemd/user/claude-meter.service"
    cmd 'systemctl --user daemon-reload'
    cmd 'systemctl --user enable --now claude-meter.service'
    cmd 'loginctl enable-linger'
    say "   To look at it:"
    cmd 'systemctl --user status claude-meter.service'
else
    if [ "$UNIT_OK" = no ]; then
        say "2. The background counter: no service unit can be made for this folder, because its path (or the Python's) holds a quote, a backslash or a dollar sign, which print-unit refuses. Start it by hand instead (it stops when the computer restarts):"
    else
        say '2. The background counter: without systemctl it cannot run as a service. Start it by hand instead (it stops when the computer restarts):'
    fi
    cmd "nohup $P serve >/dev/null 2>&1 &"
fi
say ""
if [ -n "$PANEL" ]; then
    say "3. The panel item:"
else
    say "3. The panel item (needs the Xfce panel, which was not found here):"
fi
if [ "$GENMON" = no ]; then
    say "   Install the Generic Monitor plugin first:"
    cmd 'sudo apt install xfce4-genmon-plugin'
elif [ "$GENMON" = unknown ]; then
    say "   If the Generic Monitor plugin is not installed, install it first:"
    cmd 'sudo apt install xfce4-genmon-plugin'
fi
say "   Right-click the panel, Panel, Add New Items, choose Generic Monitor, Add."
say "   Right-click the new item, Properties; put this into the Command field:"
cmd "$P genmon"
say "   Switch the Label off; set the Period to 5 seconds."
[ "$PROBLEMS" -eq 0 ] || { say ""; say "$PROBLEMS problem(s) above to fix, then run ./install.sh again."; exit 1; }
exit 0
