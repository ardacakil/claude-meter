#!/bin/bash
# claude-meter install check. Installs nothing and needs no sudo; safe to run again.
# On macOS it checks Python 3, the duckdb program and SwiftBar, makes the plugin executable, creates settings.json
# when missing (from settings.example.json), counts once and prints this week's figure, then the manual steps.
# On Linux (Xubuntu) it hands over to linux/install_linux.sh at once (the same kind of check for a terminal
# command, the Xfce panel item and the background counter; it changes no file mode). Other systems: it stops.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE" || exit 1
PROBLEMS=0
say() { printf '%s\n' "$*"; }
bad() { printf 'PROBLEM: %s\n' "$*"; PROBLEMS=$((PROBLEMS + 1)); }

# 1. the system: macOS goes on here; Linux hands over to linux/install_linux.sh; anything else stops
SYSTEM="$(uname -s)"
if [ "$SYSTEM" = "Linux" ]; then
    exec bash "$HERE/linux/install_linux.sh" "$@"
elif [ "$SYSTEM" != "Darwin" ]; then
    say "This meter runs on macOS (with SwiftBar) and on Linux (Xubuntu); this system is '$SYSTEM'. Stopping."; exit 1
fi
say "macOS $(sw_vers -productVersion 2>/dev/null)"

# 2. Python 3.8 or newer. The plugin's first line is /usr/bin/python3 (Apple's, from the developer tools), because
#    SwiftBar does not load your shell's PATH.
PY=/usr/bin/python3
if ! xcode-select -p >/dev/null 2>&1; then
    bad "the developer tools (which bring /usr/bin/python3) are not installed. Run:  xcode-select --install"
    PY=""
else
    V="$("$PY" -V 2>&1 | awk '{print $2}')"
    MAJOR="${V%%.*}"; REST="${V#*.}"; MINOR="${REST%%.*}"
    if [ "$MAJOR" = "3" ] && [ "${MINOR:-0}" -ge 8 ] 2>/dev/null; then
        say "Python $V at $PY"
    else
        bad "$PY is version '$V'; the meter needs Python 3.8 or newer"; PY=""
    fi
fi

# 3. duckdb, in the order usage_check.py searches (settings.json duckdb_path and CLAUDE_METER_DUCKDB come first)
DUCKDB=""
for p in "${CLAUDE_METER_DUCKDB:-}" "$HOME/.local/bin/duckdb" "$HOME/.duckdb/cli/latest/duckdb" /opt/homebrew/bin/duckdb /usr/local/bin/duckdb "$(command -v duckdb 2>/dev/null)"; do
    if [ -n "$p" ] && [ -x "$p" ] && [ -f "$p" ]; then DUCKDB="$p"; break; fi
done
if [ -n "$DUCKDB" ]; then
    say "duckdb $("$DUCKDB" -no-agent --version 2>/dev/null || "$DUCKDB" --version 2>/dev/null) at $DUCKDB"
else
    bad "the DuckDB command line program was not found. Install it from duckdb.org and put it at $HOME/.local/bin/duckdb (or set duckdb_path in settings.json)"
fi

# 4. SwiftBar
if [ -d /Applications/SwiftBar.app ]; then
    say "SwiftBar found in /Applications"
else
    bad "SwiftBar is not installed. With Homebrew:  brew install --cask swiftbar"
fi

# 5. the plugin and the settings file
chmod +x "$HERE/plugin/claude-meter.py" "$HERE/usage_check.py"
if [ ! -f "$HERE/settings.json" ]; then
    cp "$HERE/settings.example.json" "$HERE/settings.json"
    say "created settings.json (look, interval, sources, paths: see README.md)"
elif ! grep -q '"sources"' "$HERE/settings.json" && [ -n "$PY" ]; then
    "$PY" "$HERE/plugin/claude-meter.py" --set-source claude_code on --settings "$HERE/settings.json" \
        && say "settings.json kept; added sources (Claude Code and Hermes both counted)"
else
    say "settings.json kept as it is"
fi

# 6. count once and show the week
if [ -n "$PY" ] && [ -n "$DUCKDB" ]; then
    OUT="$(env -u AI_AGENT "$PY" "$HERE/usage_check.py" --status 2>&1 | tail -1)"
    USD="$(printf '%s' "$OUT" | grep -o '"usd": [0-9.]*' | head -1 | awk '{print $2}')"
    OK="$(printf '%s' "$OUT" | grep -o '"ok": [a-z]*' | awk '{print $2}')"
    ERR="$(printf '%s' "$OUT" | grep -o '"error": "[^"]*"' | sed 's/"error": //')"
    if [ "$OK" = "true" ] && [ -n "$USD" ]; then
        say "This week so far (since Friday 06:00) at API prices: \$$(printf '%.2f' "$USD")"
    elif [ -n "$USD" ]; then
        say "This week so far: \$$(printf '%.2f' "$USD"), with a problem: $ERR"
    else
        bad "the counter did not run: $OUT"
    fi
fi

# 7. what is left to do by hand
say ""
say "Three steps left, by hand:"
say "  1. Open SwiftBar (in /Applications)."
say "  2. When it asks for a plugin folder, choose:  $HERE/plugin"
say "     (later: SwiftBar menu, Preferences, Plugin Folder)"
say "  3. Hold Cmd and drag the meter in the menu bar to where you want it, for example next to the battery."
if [ -d /Applications/SwiftBar.app ] && [ -t 0 ]; then
    printf 'Point SwiftBar at %s now (defaults write com.ameba.SwiftBar PluginDirectory)? Type y to do it: ' "$HERE/plugin"
    read -r ANSWER
    if [ "$ANSWER" = "y" ]; then
        defaults write com.ameba.SwiftBar PluginDirectory "$HERE/plugin" && say "Done. Quit and open SwiftBar again to load it."
    else
        say "Left unchanged."
    fi
fi
[ "$PROBLEMS" -eq 0 ] || { say ""; say "$PROBLEMS problem(s) above to fix, then run ./install.sh again."; exit 1; }
exit 0
