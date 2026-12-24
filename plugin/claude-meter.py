#!/usr/bin/python3
# <xbar.title>claude-meter</xbar.title>
# <xbar.version>v2.0</xbar.version>
# <xbar.author>Arda Cakil</xbar.author>
# <xbar.desc>This week's Claude Code and Hermes usage at API prices (week from Friday 06:00), as text or digit wheels.</xbar.desc>
# <xbar.dependencies>python</xbar.dependencies>
# <swiftbar.type>streamable</swiftbar.type>
# <swiftbar.runInBash>false</swiftbar.runInBash>
"""One streamable SwiftBar plugin with two looks: the text title (font Menlo, counting up) and a picture of digit
wheels (rolling). Only shows: it starts ONE `usage_check.py --watch` child and turns its JSON lines into the menu.
It counts nothing, opens no database, reads no transcript and makes no network request. The 'Week 55% ...' line and
its submenu (the Claude subscription's own limits) come from the same JSON line, field claude_limits.

The look and the child's interval come from settings.json in the project folder (created with the defaults
{"look": "wheels", "interval": 1.5, "sources": {"claude_code": true, "hermes": true}} when missing). The dropdown
lines 'Look: digit wheels' and 'Look: text' run this same file with --set-look (no restart); the running plugin
sees the file's change within about half a second and switches the title. A wrong settings file falls back to the
defaults and says so in one dropdown line. The lines 'Count Claude Code' and 'Count Hermes' run this file with
--set-source; usage_check.py reads the sources itself (its --watch notices the file's change), this plugin only
shows the ticks and leaves out the lines of a source that is switched off.

Test settings come from the environment only: CLAUDE_METER_DB, CLAUDE_METER_ROOT, CLAUDE_METER_HERMES_DB,
CLAUDE_METER_INTERVAL (wins over the settings file), CLAUDE_METER_PRICES, CLAUDE_METER_MODEL_NAMES (passed on as
--db, --root, --hermes-db, --interval, --prices, --model-names) and CLAUDE_METER_SETTINGS (another settings file).
  claude-meter.py                       run as the plugin
  claude-meter.py --set-look text       rewrite the settings file with look text (or wheels), then exit
  claude-meter.py --set-source hermes off   switch a source (claude_code or hermes) off or on, then exit

Picture: the saved SwiftBar README documents image=, NOT image width/height parameters. The PNG is 44 pixels
high with 144 DPI pHYs metadata (intended height 22 points). Dollar wheels have leading zeros to keep at least
three windows, and grow as needed.
"""
import base64
import json
import math
import os
import select
import signal
import struct
import subprocess
import sys
import time
import zlib
from datetime import datetime

# ---- begin: claude-meter-retro.py lines 29-219 (the digit wheel picture and its roll), unchanged
HEIGHT, WINDOW, WHEEL, GAP = 44, 36, 22, 2
FONT = {
    '0': ('01110', '11011', '11011', '11011', '11011', '11011', '01110'),
    '1': ('00100', '01100', '00100', '00100', '00100', '00100', '01110'),
    '2': ('01110', '11011', '00011', '00110', '01100', '11000', '11111'),
    '3': ('11110', '00011', '00011', '01110', '00011', '00011', '11110'),
    '4': ('00011', '00111', '01111', '11011', '11111', '00011', '00011'),
    '5': ('11111', '11000', '11000', '11110', '00011', '00011', '11110'),
    '6': ('01110', '11000', '11000', '11110', '11011', '11011', '01110'),
    '7': ('11111', '00011', '00011', '00110', '00110', '01100', '01100'),
    '8': ('01110', '11011', '11011', '01110', '11011', '11011', '01110'),
    '9': ('01110', '11011', '11011', '01111', '00011', '00011', '01110'),
    '$': ('00100', '01111', '10100', '01110', '00101', '11110', '00100'),
    '!': ('00100', '01110', '01110', '00100', '00100', '00000', '00100'),
    '-': ('00000', '00000', '00000', '11111', '00000', '00000', '00000'),
    '+': ('00000', '00100', '00100', '11111', '00100', '00100', '00000'),
}
PLUS = 14   # extra pixels after the cents for the small '+' (total incomplete)


def chunk(kind, payload):
    return (struct.pack('>I', len(payload)) + kind + payload
            + struct.pack('>I', zlib.crc32(kind + payload) & 0xffffffff))


def encode_png(width, height, rows):
    """RGB scanlines, no filters. Level 1 favours latency over file size."""
    raw = b''.join(b'\0' + row for row in rows)
    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'pHYs', struct.pack('>IIB', 5669, 5669, 1))
            + chunk(b'IDAT', zlib.compress(raw, 1)) + chunk(b'IEND', b''))


def glyph_bit(char, x, y, scale=3):
    x, y = x - (WHEEL - 5 * scale) // 2, y - (WINDOW - 7 * scale) // 2
    return (0 <= x < 5 * scale and 0 <= y < 7 * scale
            and FONT[char][y // scale][x // scale] == '1')


def wheel_strips():
    """Precompute both circular strips and every clipped/shaded pixel phase once.

    Each frame thereafter is only row slices/joins and zlib: no glyph drawing,
    per-pixel shading or allocation of a two-dimensional pixel array.
    """
    masks = [bytes(glyph_bit(str(d), x, y) for x in range(WHEEL))
             for d in range(10) for y in range(WINDOW)]
    palettes = []
    for light in (False, True):
        phases = []
        for offset in range(10 * WINDOW):
            rows = []
            for y in range(WINDOW):
                edge = min(y, WINDOW - 1 - y)
                shade = (0.68, 0.76, 0.84, 0.91, 0.96)[min(edge, 4)] if edge < 5 else 1.0
                bg, fg = ((232, 225, 207), (31, 34, 35)) if light else ((28, 32, 33), (249, 242, 220))
                colors = [bytes(int(c * shade) for c in rgb) for rgb in (bg, fg)]
                rows.append(b''.join(colors[b] for b in masks[(offset + y) % len(masks)]))
            phases.append(tuple(rows))
        palettes.append(tuple(phases))
    return tuple(palettes)


STRIPS = wheel_strips()
SHELLS = {}


def shell(n, warning, unknown, plus=False):
    """Fixed, opaque metal bezel: contrast does not depend on menu bar theme.
    plus: a small '+' after the cents (the total is incomplete); the picture is PLUS pixels wider."""
    key = (n, warning, unknown, plus)
    if key in SHELLS:
        return SHELLS[key]
    width = 26 + n * (WHEEL + GAP) + 8 + 18 + (PLUS if plus else 0)
    rows = []
    xs = []
    x = 26
    for i in range(n):
        if i == n - 2:
            x += 8
        xs.append(x)
        x += WHEEL + GAP
    for y in range(HEIGHT):
        color = (123, 132, 132) if y in (0, HEIGHT - 1) else ((202, 207, 202) if y == 1 else (63, 72, 73))
        row = bytearray(bytes(color) * width)
        # Dual-tone rim and fixed dollar sign, drawn once per layout.
        row[:3] = row[-3:] = bytes((123, 132, 132))
        for gx in range(WHEEL):
            if glyph_bit('$', gx, y - 4):
                row[(gx + 2) * 3:(gx + 3) * 3] = bytes((245, 235, 204))
            if warning and glyph_bit('!', gx, y - 4, scale=2):
                px = width - 20 + gx
                if px < width - 1:
                    row[px * 3:(px + 1) * 3] = bytes((255, 195, 51))
            if plus and glyph_bit('+', gx, y - 4, scale=2):
                px = xs[-1] + WHEEL - 2 + gx          # glyph columns 6..15 land 4..13 pixels after the cents
                row[px * 3:(px + 1) * 3] = bytes((245, 235, 204))   # the colour of the '$' sign
        if 31 <= y < 35:
            dx = xs[-2] - 6
            row[dx * 3:(dx + 4) * 3] = bytes((249, 242, 220)) * 4
        for i, wx in enumerate(xs):
            if 4 <= y < 40:
                row[(wx - 1) * 3:wx * 3] = bytes((12, 17, 18))
                row[(wx + WHEEL) * 3:(wx + WHEEL + 1) * 3] = bytes((150, 153, 145))
                if unknown:
                    bg, fg = ((232, 225, 207), (31, 34, 35)) if i >= n - 2 else ((28, 32, 33), (249, 242, 220))
                    row[wx * 3:(wx + WHEEL) * 3] = b''.join(bytes(fg if glyph_bit('-', xx, y - 4) else bg) for xx in range(WHEEL))
        rows.append(bytes(row))
    # Only static segments between wheel windows are needed at frame time.
    pieces = []
    for row in rows[4:40]:
        pieces.append(tuple([row[:xs[0] * 3]]
                            + [row[(xs[i] + WHEEL) * 3:xs[i + 1] * 3] for i in range(n - 1)]
                            + [row[(xs[-1] + WHEEL) * 3:]]))
    SHELLS[key] = width, tuple(rows), tuple(pieces)
    return SHELLS[key]


def digit_count(cents):
    return max(5, len(str(max(0, int(cents)))))


def wheel_positions(cents, n=None):
    """Unwrapped turns, least significant wheel first. Carry only at ...9 -> ...0."""
    n = n or digit_count(cents)
    result = [float(cents)]
    for place in range(1, n):
        divisor = 10 ** place
        turns, remainder = divmod(cents, divisor)
        result.append(float(turns) + max(0.0, remainder - (divisor - 1)))
    return tuple(result)


def render_positions(positions, warning=False, unknown=False, plus=False):
    n = len(positions)
    width, fixed, pieces = shell(n, bool(warning), unknown, bool(plus) and not unknown)
    if unknown:
        return encode_png(width, HEIGHT, fixed)
    wheels = [STRIPS[i >= n - 2][int(round((p % 10) * WINDOW)) % (10 * WINDOW)]
              for i, p in enumerate(reversed(positions))]
    rows = list(fixed[:4])
    for y in range(WINDOW):
        segment = pieces[y]
        rows.append(b''.join(part for i in range(n) for part in (segment[i], wheels[i][y])) + segment[-1])
    rows.extend(fixed[40:])
    return encode_png(width, HEIGHT, rows)


def render_rest(cents, warning=False, plus=False):
    return render_positions(wheel_positions(cents or 0), warning, cents is None, plus)


FRAMES, COUNT_SECONDS, RESTART_SECONDS = 20, 1.0, 5.0


class Roll:
    """One second of forward travel, retaining the exact displayed phase on retarget.

    Up to ten cents: every cent turn and carry is represented in continuous
    phase (at least two frames per cent, so a carry cannot fall between frames).
    Larger jumps: skip full revolutions, never reverse any wheel; a changed digit
    still travels forward through its intervening digits. This prevents a
    higher wheel from snapping when sampling would skip its brief carry phase,
    and avoids aliasing thousands of revolutions into twenty frames.
    """
    def __init__(self, positions, target, scalar=None):
        self.target = target
        self.n = max(len(positions), digit_count(target))
        self.start = tuple(positions) + (0.0,) * (self.n - len(positions))
        self.scalar = scalar if scalar is not None and 0 <= target - scalar <= 10 else None
        self.travel = tuple(((target // (10 ** i)) % 10 - (p % 10)) % 10
                            for i, p in enumerate(self.start))

    def scalar_at(self, step):
        if step == FRAMES:
            return self.target
        if self.scalar is not None:
            return self.scalar + (self.target - self.scalar) * step / FRAMES
        return None

    def positions(self, step):
        if step == 0:
            return self.start
        if step == FRAMES:
            return wheel_positions(self.target, self.n)
        value = self.scalar_at(step)
        if value is not None:
            return wheel_positions(value, self.n)
        t = step / FRAMES
        return tuple(p + distance * t for p, distance in zip(self.start, self.travel))
# ---- end: claude-meter-retro.py lines 29-219

HERE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))   # the folder of usage_check.py
SCRIPT = os.path.join(HERE, "usage_check.py")
SELF = os.path.realpath(__file__)                                      # the Look items run this file
PY = sys.executable
MENLO = "font=Menlo size=13"    # text look: every character, digits included, has the same width
WARN = "color=orange"           # old prices, total incomplete
GREY = "color=gray"             # the Claude limits when they are not known
INFO = "color=black,white"      # information lines: dark on a light menu, white on a dark menu (README: color)
LOOKS = (("wheels", "digit wheels"), ("text", "text"))
DEFAULTS = {"look": "wheels", "interval": 1.5, "sources": {"claude_code": True, "hermes": True}}
SOURCE_NAMES = (("claude_code", "Claude Code"), ("hermes", "Hermes"))
SETTINGS = os.environ.get("CLAUDE_METER_SETTINGS") or os.path.join(HERE, "settings.json")
LIMITS_OLD_MINUTES = 10         # Claude limits read longer ago than this show their age
POLL = 0.5                      # seconds: the longest wait before the settings file's time is looked at again

opts, check_opts = [], []   # check_opts: the same settings for "Check now", without --interval
for env, flag in (("CLAUDE_METER_DB", "--db"), ("CLAUDE_METER_ROOT", "--root"),
                  ("CLAUDE_METER_HERMES_DB", "--hermes-db"), ("CLAUDE_METER_INTERVAL", "--interval"),
                  ("CLAUDE_METER_PRICES", "--prices"), ("CLAUDE_METER_MODEL_NAMES", "--model-names")):
    if os.environ.get(env):
        opts += [flag, os.environ[env]]
        check_opts += [flag, os.environ[env]] if flag != "--interval" else []
look_opts = ["--settings", SETTINGS] if os.environ.get("CLAUDE_METER_SETTINGS") else []


# ------------------------------------------------------------------ settings.json

def write_settings(path, values):
    """Write the whole file at once (a new file, then a rename): a reader never sees half a file."""
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w") as f:
        f.write(json.dumps(values, indent=2) + "\n")
    os.replace(tmp, path)


def read_settings(path):
    """-> (look, interval, problem). A missing file is created with the defaults; a wrong value falls back to its
    default and problem says what was wrong (None when the file is fine)."""
    look, interval = DEFAULTS["look"], DEFAULTS["interval"]
    both = "using the defaults (look %s, interval %s seconds)" % (dict(LOOKS)[look], interval)
    try:
        with open(path) as f:
            raw = f.read()
    except FileNotFoundError:
        try:
            write_settings(path, DEFAULTS)
            return look, interval, None
        except OSError as e:
            return look, interval, "settings.json is missing and could not be made (%s): %s" % (e.strerror, both)
    except (OSError, UnicodeError) as e:
        return look, interval, "settings.json could not be read (%s): %s" % (getattr(e, "strerror", None) or e, both)
    try:
        s = json.loads(raw)
    except ValueError:
        s = None
    if not isinstance(s, dict):
        what = "empty" if not raw.strip() else "not valid JSON" if s is None else "not a JSON object"
        return look, interval, "settings.json is %s: %s" % (what, both)
    wrong = []
    if s.get("look") in dict(LOOKS):
        look = s["look"]
    else:
        wrong.append("a wrong look %s: using %s" % (json.dumps(s.get("look")), dict(LOOKS)[look]))
    v = s.get("interval")
    if not isinstance(v, bool) and isinstance(v, (int, float)) and 0.2 <= v <= 3600:
        interval = float(v)
    else:
        wrong.append("a wrong interval %s: using %s seconds" % (json.dumps(v), interval))
    return look, interval, ("settings.json has " + "; and ".join(wrong)) if wrong else None


def file_key(path):
    try:
        st = os.stat(path)
        return st.st_mtime_ns, st.st_size, st.st_ino
    except OSError:
        return None


def set_look(argv):
    """claude-meter.py --set-look LOOK [--settings PATH]: keep the file's other valid values, set look, exit."""
    look = argv[argv.index("--set-look") + 1] if argv.index("--set-look") + 1 < len(argv) else None
    path = argv[argv.index("--settings") + 1] if "--settings" in argv else SETTINGS
    if look not in dict(LOOKS):
        sys.stderr.write("--set-look needs one of: %s\n" % ", ".join(dict(LOOKS)))
        return 2
    _, interval, _ = read_settings(path)
    s = settings_dict(path)
    s.update(look=look, interval=interval)
    write_settings(path, s)
    return 0


def settings_dict(path):
    """The settings file as a dict (the defaults when missing or broken), to change one key and keep the others."""
    try:
        with open(path) as f:
            s = json.load(f)
    except (OSError, ValueError, UnicodeError):
        s = None
    return s if isinstance(s, dict) else json.loads(json.dumps(DEFAULTS))


def sources_on(path):
    """-> {"claude_code": bool, "hermes": bool}, read as usage_check.py reads it: only false switches a source off."""
    src = settings_dict(path).get("sources")
    src = src if isinstance(src, dict) else {}
    return dict((k, src.get(k) is not False) for k, _ in SOURCE_NAMES)


def set_source(argv):
    """claude-meter.py --set-source SOURCE on|off [--settings PATH]: keep every other value, switch one source."""
    i = argv.index("--set-source")
    name, value = (argv[i + 1:i + 3] + [None, None])[:2]
    path = argv[argv.index("--settings") + 1] if "--settings" in argv else SETTINGS
    if name not in dict(SOURCE_NAMES) or value not in ("on", "off"):
        sys.stderr.write("--set-source needs one of: %s, then on or off\n" % ", ".join(dict(SOURCE_NAMES)))
        return 2
    s = settings_dict(path)
    s["sources"] = sources_on(path)
    s["sources"][name] = value == "on"
    write_settings(path, s)
    return 0


look, interval, settings_problem = DEFAULTS["look"], DEFAULTS["interval"], None
sources = dict(DEFAULTS["sources"])


# ------------------------------------------------------------------ the dropdown (both looks)

def clean(text):
    """One menu line: no line break and no '|' (it starts the parameters)."""
    return " ".join(str(text).split()).replace("|", "/")


def money(cents):
    return "${:,.2f}".format(cents / 100)


def usd(x):
    return "no price" if x is None else money(round(x * 100))


def when(s, fmt="%a %d %b %H:%M"):
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").strftime(fmt)


def limit_lines(d):
    """The Claude subscription's own limits: '---', one summary line, a submenu with one line per limit; one grey line
    when nothing is known; nothing when they are switched off (or the counter is an older one)."""
    c = (d or {}).get("claude_limits") or {}
    if not c.get("on"):
        return []
    rows, why, age = c.get("rows") or [], c.get("error"), c.get("age_minutes") or 0
    if not rows:
        return ["---", clean("Claude limits: not known (%s)" % (why or "not read yet"))[:200] + " | " + GREY]
    ago = "%d min" % age if age < 120 else "%d hours" % (age // 60) if age < 2880 else "%d days" % (age // 1440)
    old = age >= LIMITS_OLD_MINUTES
    day = lambda r: when(r["resets_at"], "%a %H:%M")

    def text(r, percent, joint):
        if r["passed"]:                       # the percent is from before the reset: not shown as if it still held
            return "reset %s, new figure not read yet" % day(r)
        return percent % r["percent"] + (joint + "resets " + day(r) if r["resets_at"] else "")
    main = next((r for r in rows if r["kind"] == "weekly_all"), rows[0])
    title = "Week " if main["kind"] == "weekly_all" else "Claude limit, %s: " % main["name"]
    out = ["---", clean(title + text(main, "%d%%", " \u00b7 ") + (" (%s old)" % ago if old else ""))]
    out += ["--" + clean("Claude limit, %s: %s" % (r["name"], text(r, "%d%% used", ", "))) for r in rows]
    if old or why:
        out.append("--" + clean("Read %s ago%s" % (ago, "; last try: " + why if why else ""))[:200] + " | " + GREY)
    return out


def dropdown(d, problem, notice=None):
    """Everything after the first '---'. The block between the markers is the old text plugin's dropdown, except that
    the lines under 'By model' start with '--' (SwiftBar: a submenu of the line above them); then every information
    line (a line without parameters) gets INFO, the warning lines keep their colours."""
    out = []
    # ---- begin: old plugin/claude-meter.py lines 78-116, unchanged but for the '--' of the 'By model' submenu
    # and the limit_lines
    if problem:
        out.append(clean("Meter problem: " + problem)[:200] + " | color=red")
    if notice:
        out.append(clean(notice))
    if d and d.get("incomplete"):
        out.append(clean("Total incomplete: no price for " + ", ".join(d.get("unpriced") or [])) + " | " + WARN)
    if d and d.get("usd") is not None:
        out += ["Today " + usd(d["usd_today"]),
                "This week " + usd(d["usd"]) + " (since " + when(d["week_start"]) + ")",
                "Hours left in the week: %d" % max(0, int(d["hours_left"])),
                "Claude Code " + usd(d["usd_claude_code"]),
                "Hermes " + usd(d["usd_hermes"]),
                "Main sessions " + usd(d["usd_main"]),
                "Subagents " + usd(d["usd_subagents"])]
        out += limit_lines(d)
        out += ["---", "By model"]
        for m in d["by_model"]:
            out.append("--" + clean("%s, %s, %s: %s" % ("Claude Code" if m["source"] == "claude_code" else "Hermes",
                                                         "subagents" if m["side"] == "subagent" else "main",
                                                         m["model"], usd(m["usd"]))))
        for m in d.get("not_counted") or []:
            out.append("--" + clean("Not counted: %s %s (%s, %s)" % (m["model"], usd(m["usd"]),
                                    "Claude Code" if m["source"] == "claude_code" else "Hermes",
                                    "subagents" if m["side"] == "subagent" else "main")))
        out += ["---", "Input " + usd(d["usd_input"]), "Cache write " + usd(d["usd_cache_write"]),
                "Cache read " + usd(d["usd_cache_read"]), "Output " + usd(d["usd_output"]), "---"]
        if d["unpriced"]:
            out.append(clean("Models without a price: " + ", ".join(d["unpriced"])))
        if d.get("prices_old"):
            out.append("Prices read on %s (%d days ago, check them) | %s" % (d["prices_read_on"], d["prices_age_days"], WARN))
        else:
            out.append("Prices read on " + str(d["prices_read_on"]))
        out.append(clean(d["hermes_cache_write_note"]))
        c = d["last_check"]
        if c:
            out.append(clean("Last check: %s, %s, %s" % (when(c["cutoff_at"]), "week total not stored"
                       if c["usd_week"] is None else usd(c["usd_week"]),
                       {True: "agrees", False: "DOES NOT AGREE", None: "agreement not recorded"}[c["agrees_with_hours"]])))
        else:
            out.append("Last check: none yet")
    else:
        out += limit_lines(d)[1:]             # no dollar figures: the limits do not depend on them
    # ---- end: old plugin/claude-meter.py lines 78-116
    out = source_lines(out, d)
    out = [l if l == "---" or " | " in l else l + " | " + INFO for l in out]
    if settings_problem:
        out.append(clean(settings_problem)[:200] + " | " + WARN)
    for value, label in LOOKS:
        params = " ".join("param%d=%s" % (i + 1, a) for i, a in enumerate(["--set-look", value] + look_opts))
        out.append("Look: %s | %sbash=%s %s terminal=false" % (label, "checked=true " if value == look else "", SELF, params))
    for name, label in SOURCE_NAMES:
        params = " ".join("param%d=%s" % (i + 1, a) for i, a in enumerate(
            ["--set-source", name, "off" if sources[name] else "on"] + look_opts))
        out.append("Count %s | %sbash=%s %s terminal=false" % (label, "checked=true " if sources[name] else "", SELF, params))
    params = " ".join("param%d=%s" % (i + 1, a) for i, a in enumerate([SCRIPT] + check_opts))
    out.append("Check now | bash=%s %s terminal=false" % (PY, params))
    return out


def source_lines(out, d):
    """The sources as the counter reported them (d["sources"]; a line without it: both on and found). A source
    switched off loses its line ('Claude Code $..' or 'Hermes $..') and, for Hermes, the cache write note; a source
    that is on but not found on this Mac shows 'Hermes: not found on this Mac' instead of its figure. The by-model
    lines need nothing here: the counter leaves a switched off source out of every total."""
    src = (d or {}).get("sources") or {}
    if not src:
        return out
    note = clean(d.get("hermes_cache_write_note") or "")
    res = []
    for l in out:
        name = next((n for n, label in SOURCE_NAMES if l.startswith(label + " $") or l == label + " no price"), None)
        if name and src.get(name, {}).get("on") is False:
            continue
        if name and src.get(name, {}).get("found") is False:
            l = dict(SOURCE_NAMES)[name] + ": not found on this Mac"
        if note and l == note and src.get("hermes", {}).get("on") is False:
            continue
        res.append(l)
    if not any(v.get("on", True) for v in src.values()):
        res.insert(0, "No source is switched on: tick Count Claude Code or Count Hermes below")
    return res


def text_menu(shown, d, problem, notice=None):
    """Text look: the title as the old text plugin made it, ---, the dropdown."""
    title = (money(shown) if shown is not None else "$-.--")
    if shown is not None and d and d.get("incomplete"):
        title += "+"                          # a model without a price: the total is at least this
    if problem:
        title = "\u26a0 " + title             # a stale figure is marked, never shown as fresh
    return "\n".join([title + " | " + MENLO, "---"] + dropdown(d, problem, notice)) + "\n"


def menu(png, d, problem, notice=None):
    """Wheels look (called by Display.text): title image, ---, the dropdown."""
    return "\n".join([' | image=' + base64.b64encode(png).decode('ascii'), '---'] + dropdown(d, problem, notice)) + "\n"


class TextMeter:
    """The text look's state: the old text plugin's loop (count up in up to 20 steps over 1 second; a first or a lower
    figure is shown directly), with the same data for the dropdown at the same moments."""
    def __init__(self):
        self.data = self.good = None          # the last line; the last line with ok true
        self.shown = self.target = None
        self.count = []                       # frames still to show: (time, cents)
        self.problem = None
        self.d = None                         # the data the dropdown is built from
        self.notice = "Starting the counter"

    def text(self):
        return text_menu(self.shown, self.d, self.problem, self.notice)

    def stopped(self, problem):               # the child exited
        self.problem, self.count, self.d, self.notice = problem, [], self.good, None

    def restarted(self, problem):
        self.problem, self.d, self.notice = problem, self.good, None

    def update(self, lines):
        changed = False
        for d in lines:
            if not isinstance(d, dict):
                continue
            self.data, changed = d, True
            self.problem = None if d.get("ok") else (d.get("error") or "unknown")
            if d.get("ok"):
                self.good = d
            new = None if d.get("usd") is None else int(round(d["usd"] * 100))
            if new is None:
                continue
            if self.shown is None or new < (self.target if self.count else self.shown):
                self.shown, self.target, self.count = new, new, []   # first figure or a lower one: shown directly
            elif new > (self.target if self.count else self.shown):
                self.target = new                     # count up from the figure on screen to the newest target
                n = min(FRAMES, self.target - self.shown)
                t = time.time()
                self.count = [(t + COUNT_SECONDS * i / n, self.shown + ((self.target - self.shown) * (i + 1) + n - 1) // n)
                              for i in range(n)]
        if changed:
            self.d, self.notice = self.good or self.data, None
        return changed

    def wait(self, now):
        return max(0.0, self.count[0][0] - now) if self.count else None

    def advance(self):
        if self.count and time.time() >= self.count[0][0] - 0.001:
            self.shown = self.count.pop(0)[1]
            self.d = self.good or self.data
            return True
        return False


class Display:
    """Latest authoritative data plus the last frame actually sent to SwiftBar."""
    def __init__(self):
        self.good = None
        self.problem = None
        self.target = None
        self.raw = None
        self.positions = wheel_positions(0)
        self.scalar = None
        self.roll = None
        self.step = 0
        self.started = 0.0

    def rest(self, cents):
        self.target = cents
        self.positions = wheel_positions(cents or 0)
        self.scalar = cents
        self.roll = None

    def fail(self, problem):
        self.problem = str(problem)
        # An error's usd is not authoritative. Settle on the last GOOD target,
        # never a false line's number or a half-rolled temporary figure.
        self.rest(self.target)

    def update(self, d, now):
        if not isinstance(d, dict):
            return
        if not d.get('ok'):
            self.fail(d.get('error') or 'unknown')
            return
        raw = d.get('usd')
        if raw is None or not isinstance(raw, (int, float)) or not math.isfinite(raw) or raw < 0:
            self.fail('the counter did not provide a valid dollar figure')
            return
        new = int(round(raw * 100))
        week_changed = self.good and d.get('week_start') != self.good.get('week_start')
        previous_raw = self.raw
        self.good, self.problem, self.raw = d, None, raw
        if (self.target is None or week_changed or raw < previous_raw
                or (raw != previous_raw and raw - previous_raw < 0.01 - 1e-10)):
            self.rest(new)
        elif new > self.target:
            self.roll = Roll(self.positions, new, self.scalar)
            self.positions = self.roll.positions(0)
            self.target, self.step, self.started = new, 0, now
        # Duplicate/metadata-only lines do not restart or interrupt a roll.

    def advance(self, now):
        if self.roll and now >= self.started + COUNT_SECONDS * (self.step + 1) / FRAMES:
            self.step += 1
            self.positions = self.roll.positions(self.step)
            self.scalar = self.roll.scalar_at(self.step)
            if self.step == FRAMES:
                self.rest(self.target)
            return True
        return False

    def text(self, notice=None):
        plus = bool(self.good and self.good.get('incomplete'))   # the text plugin's '+' after the figure
        return menu(render_positions(self.positions, bool(self.problem), self.target is None, plus),
                    self.good, self.problem, notice)


# ------------------------------------------------------------------ the loop

child = None
last_output = None


def stop(*a):
    """SIGTERM (SwiftBar stopping the plugin), SIGINT or SIGHUP: stop the one child, then exit; nothing is left."""
    if child and child.poll() is None:
        child.terminate()
        try:
            child.wait(3)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
    os._exit(0)


def show(text, dedupe):
    """Print one version; versions after the first are preceded by ~~~. The wheels look skips a version equal to
    the last one printed (as the wheel plugin did); the text look prints every version (as the text plugin did)."""
    global last_output
    if dedupe and text == last_output:
        return
    try:
        sys.stdout.write(text if last_output is None else "~~~\n" + text)
        sys.stdout.flush()
    except (BrokenPipeError, ValueError):
        stop()
    last_output = text


def start():
    """The one --watch child. The interval: CLAUDE_METER_INTERVAL if set (in opts), else the settings file's."""
    extra = [] if os.environ.get("CLAUDE_METER_INTERVAL") else ["--interval", repr(interval)]
    return subprocess.Popen([PY, SCRIPT, "--watch"] + opts + extra, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)


def main():
    global child, look, interval, settings_problem, sources
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, stop)
    look, interval, settings_problem = read_settings(SETTINGS)
    sources = sources_on(SETTINGS)
    key = file_key(SETTINGS)
    tm, wm = TextMeter(), Display()

    def current():
        return tm.text() if look == "text" else wm.text(tm.notice)

    show(current(), False)
    child = start()
    buf, restart_at, parent = b"", None, os.getppid()
    while True:
        now = time.time()
        waits = [POLL, tm.wait(now)]
        if wm.roll:
            waits.append(max(0.0, wm.started + COUNT_SECONDS * (wm.step + 1) / FRAMES - time.monotonic()))
        if restart_at is not None:
            waits.append(max(0.0, restart_at - time.monotonic()))
        wait = min(w for w in waits if w is not None)
        ready = []
        if child:
            ready, _, _ = select.select([child.stdout], [], [], wait)
        else:
            time.sleep(wait)
        if os.getppid() != parent:
            stop()                                # SwiftBar is gone
        lines, eof, restarted = [], False, False
        if ready:
            chunk = os.read(child.stdout.fileno(), 65536)
            if chunk:
                buf += chunk
                *done, buf = buf.split(b"\n")
                for l in done:
                    if l.strip():
                        try:
                            lines.append(json.loads(l))
                        except (ValueError, UnicodeError):
                            pass
            else:                                 # the child exited
                child.wait()
                child.stdout.close()
                child, buf, eof = None, b"", True
                restart_at = time.monotonic() + RESTART_SECONDS
        if restart_at is not None and time.monotonic() >= restart_at:
            child, restart_at, restarted = start(), None, True
        # the settings file: a new time, size or file means it was rewritten
        k = file_key(SETTINGS)
        switched = False
        if k != key:
            old = (look, settings_problem, sources)
            look, interval, settings_problem = read_settings(SETTINGS)
            sources = sources_on(SETTINGS)
            key = file_key(SETTINGS)
            switched = (look, settings_problem, sources) != old
        # text look state (the old text plugin's order of events)
        if eof:
            tm.stopped("the counter stopped; restarting in %d seconds" % RESTART_SECONDS)
            if look == "text":
                show(tm.text(), False)
        if restarted:
            tm.restarted("the counter restarted; waiting for its first line")
            if look == "text":
                show(tm.text(), False)
        if tm.update(lines) and not tm.count and look == "text":
            show(tm.text(), False)
        if tm.advance() and look == "text":
            show(tm.text(), False)
        # wheels look state (the old wheel plugin's order of events)
        changed = False
        for d in lines:
            wm.update(d, time.monotonic())
            changed = True
        if eof:
            wm.fail("the counter stopped; restarting in %d seconds" % RESTART_SECONDS)
            changed = True
        if restarted:
            wm.fail("the counter restarted; waiting for its first line")
            changed = True
        advanced = wm.advance(time.monotonic())
        if look == "wheels" and (advanced or (changed and not wm.roll)):
            show(wm.text(), True)
        if switched:
            show(current(), False)


if __name__ == "__main__":
    if "--set-look" in sys.argv[1:]:
        sys.exit(set_look(sys.argv[1:]))
    if "--set-source" in sys.argv[1:]:
        sys.exit(set_source(sys.argv[1:]))
    main()
