# agy-monitor

[![Platform](https://img.shields.io/badge/platform-macOS-0d1117?style=flat-square&logo=apple)](#installation-on-macos)
[![Python](https://img.shields.io/badge/python-3.9%2B-3fb950?style=flat-square&logo=python&logoColor=white)](#installation-on-macos)
[![Dashboard](https://img.shields.io/badge/dashboard-127.0.0.1%3A4599-161b22?style=flat-square)](#local-api-reference)

**`agy-monitor`** is a purpose-built, local-first macOS menu bar indicator and web telemetry dashboard for **Google Antigravity CLI (`agy`)** and **Antigravity IDE**. It tracks rolling 5-hour usage windows, prompt turns, token consumption, prompt cache hit rates, 7-day activity trends, live process status, and recent local sessions directly from `~/.gemini/`.

Repository: [https://github.com/MonowarHusain/agy-monitor](https://github.com/MonowarHusain/agy-monitor)

---

## Key Features

- **Native macOS Menu Bar Ticker & Dropdown:** Displays live rolling-window status (`◈ <turns>t · <countdown>`, or `◈ Ready` when idle) in the macOS menu bar with a native dropdown menu showing window turns, exact reset time, daily prompt/token totals, `CLI` / `IDE` process status, and one-click dashboard launch.
- **Local Dark-Mode Web Telemetry Dashboard:** Runs at [`http://127.0.0.1:4599`](http://127.0.0.1:4599) with a clean monospace dark UI that auto-refreshes every **15 seconds** (matching the menu bar's 15-second timer).
- **Rolling 5-Hour Window Tracker:** Calculates active turns within the trailing 5-hour window and computes the exact reset countdown (`Xh YYm`) and local clock time (`HH:MM AM/PM`) based on the oldest turn in the current window.
- **Daily Prompt & Token Breakdown:** Tracks today's prompt count, total input + output tokens, cached token count, and Prompt Cache Hit percentage.
- **7-Day Activity, Live Process Badges & Session Summaries:** Renders a 7-day daily prompt bar chart, live `agy` CLI (`ACTIVE`/`IDLE`) and Antigravity IDE (`ACTIVE`/`IDLE`) process status badges, and recent local session summaries indexed from `~/.gemini`.

---

## How It Works (Architecture)

`agy-monitor` runs as a single lightweight Python process (`monitor.py`) with zero external dependencies beyond `rumps` and `pyobjc-framework-Cocoa`:

1. **Incremental JSONL Log Scanning (`~/.gemini/**/*.jsonl`)**
   - Recursively inspects `.jsonl` files under `~/.gemini/` modified within the last 7 days.
   - Uses an in-memory `(st_mtime, st_size)` stat cache (`_stat_cache` / `_parsed_cache`) so unchanged files are never re-parsed on subsequent 15-second ticks.
   - Normalizes timestamps (`timestamp`, `created_at`, `createTime`, `time`, or file `mtime` fallback), user turn roles (`user`, `human`, `prompt`, `user_message`), and token metadata (`usageMetadata` / `usage` fields).
2. **Read-Only SQLite Session Inspection (`~/.gemini/**/*.db`)**
   - Opens local SQLite databases strictly in read-only URI mode (`file:<db_path>?mode=ro`, `uri=True`) to extract recent session summaries and timestamps safely without acquiring write locks or altering IDE/CLI state.
3. **Live Process Detection (`ps -axo comm`)**
   - Inspects running macOS command names via `ps -axo comm` to report whether `agy` CLI (`agy` / `.../agy`) and Antigravity IDE (`antigravity`) are currently running.
4. **Dual-Loop Runtime (`ThreadingHTTPServer` + `rumps`)**
   - Spawns a daemon thread running Python's `ThreadingHTTPServer` bound strictly to `127.0.0.1:4599` to serve the dashboard HTML (`GET /`) and telemetry JSON (`GET /api/stats`).
   - Runs `AgyMenuBarApp` (`rumps.App`) on the main Cocoa thread with a `@rumps.timer(15)` refresh loop.

---

## Metric Guide

| Metric | Source & Calculation | What It Represents |
| :--- | :--- | :--- |
| **5h Rolling Window** | Count of user turns (or fallback events) inside `[now - 5h, now]` from `~/.gemini/**/*.jsonl`; reset is `oldest_event_in_window + 5h`. | Current activity load inside a rolling 5-hour window, plus the remaining countdown and local clock time until the oldest turn expires from the window. Shows `Ready (Full)` when no turns fall within the last 5 hours. |
| **Today's Prompts** | Count of turns whose local date matches today (`YYYY-MM-DD`). | Total number of prompt turns recorded in local `~/.gemini/` JSONL transcripts since local midnight. |
| **Input vs. Output Tokens** | Sum of `promptTokenCount` / `input_tokens` / `prompt_tokens` (`today_inp`) and `candidatesTokenCount` / `output_tokens` / `completion_tokens` (`today_out`) for today. | Volume of context sent into Antigravity models (**Input**) versus tokens generated back (**Output**). The main KPI card sums both (`today_inp + today_out`) with the breakdown underneath. |
| **Prompt Cache Hit %** | `round((today_cache / today_inp) * 100, 1)` where `today_cache` sums `cachedContentTokenCount` / `cache_read_input_tokens` / `cached_tokens` (or `0.0%` if `today_inp == 0`). | Percentage of today's input tokens served from prompt cache rather than re-processed from scratch. |

---

## Installation on macOS

Using prebuilt macOS wheels for `pyobjc-framework-Cocoa` alongside `--no-deps` for `rumps` avoids source compilation errors on Apple Silicon and newer Xcode command-line toolchains.

```bash
# 1. Clone the repository
git clone https://github.com/MonowarHusain/agy-monitor.git
cd agy-monitor

# 2. Create and activate a Python virtual environment
python3 -m venv .venv
source .venv/bin/activate

# 3. Upgrade pip and install dependencies using prebuilt macOS wheels
pip install --upgrade pip
pip install --only-binary=:all: "pyobjc-framework-Cocoa>=11.1"
pip install --no-deps "rumps>=0.4.0"
```

> **Note:** If you prefer installing directly from `requirements.txt` after ensuring wheels are used for Cocoa, run the two `pip install` commands above first, or verify your environment supports binary wheels for `pyobjc-framework-Cocoa>=11.1`.

---

## Usage & Auto-Start on Login

### Foreground Run

```bash
cd /Users/monowarhusain/Development/agy-monitor
.venv/bin/python monitor.py
```

Once started, look for `◈ Ready` or `◈ <turns>t · <countdown>` in your macOS menu bar, or open [`http://127.0.0.1:4599`](http://127.0.0.1:4599) directly (or click **Open Telemetry Dashboard** from the menu bar dropdown).

### Background Launch (`nohup`)

```bash
cd /Users/monowarhusain/Development/agy-monitor
nohup .venv/bin/python monitor.py >/tmp/agy-monitor.log 2>&1 &
```

### Auto-Start on Login (`launchd`)

To run `agy-monitor` automatically whenever you log in to macOS, create `~/Library/LaunchAgents/com.imono.agy-monitor.plist` (adjusting paths if you cloned elsewhere):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.imono.agy-monitor</string>

    <key>ProgramArguments</key>
    <array>
        <string>/Users/monowarhusain/Development/agy-monitor/.venv/bin/python</string>
        <string>/Users/monowarhusain/Development/agy-monitor/monitor.py</string>
    </array>

    <key>WorkingDirectory</key>
    <string>/Users/monowarhusain/Development/agy-monitor</string>

    <key>RunAtLoad</key>
    <true/>

    <key>KeepAlive</key>
    <true/>

    <key>StandardOutPath</key>
    <string>/tmp/agy-monitor.out.log</string>

    <key>StandardErrorPath</key>
    <string>/tmp/agy-monitor.err.log</string>
</dict>
</plist>
```

Load and start the LaunchAgent:

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.imono.agy-monitor.plist
```

To stop and unload it later:

```bash
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.imono.agy-monitor.plist
```

---

## Local API Reference

The embedded `ThreadingHTTPServer` listens exclusively on `127.0.0.1:4599`.

| Method & Path | Content-Type | Description |
| :--- | :--- | :--- |
| `GET /` | `text/html; charset=utf-8` | Serves the single-page dark-mode telemetry dashboard (`HTML_PAGE`), which polls `/api/stats` every 15 seconds. |
| `GET /api/stats` | `application/json` | Triggers `collect_metrics()` (with `(mtime, size)` stat caching) and returns live Antigravity telemetry as JSON. |

### Sample `GET /api/stats` Response

```json
{
  "updated_at": "2026-12-01 21:15:00",
  "window_turns": 14,
  "reset_countdown": "3h 42m",
  "reset_clock": "12:57 AM",
  "today_turns": 28,
  "today_inp": 412500,
  "today_out": 39800,
  "today_cache": 288750,
  "cache_ratio": 70.0,
  "daily_7d": [
    { "date": "2026-11-25", "turns": 12, "tokens": 185400 },
    { "date": "2026-11-26", "turns": 19, "tokens": 294100 },
    { "date": "2026-11-27", "turns": 8, "tokens": 112300 },
    { "date": "2026-11-28", "turns": 24, "tokens": 376900 },
    { "date": "2026-11-29", "turns": 15, "tokens": 210450 },
    { "date": "2026-11-30", "turns": 31, "tokens": 498200 },
    { "date": "2026-12-01", "turns": 28, "tokens": 452300 }
  ],
  "cli_running": true,
  "ide_running": true,
  "sessions": [
    {
      "title": "Refactor API client retry logic",
      "updated": "2026-12-01 21:10:12"
    }
  ]
}
```

---

## Privacy & Security

- **Zero External Network Calls:** `agy-monitor` never phones home, sends analytics, or makes outbound HTTP requests. All data stays on your Mac.
- **Read-Only Access to `~/.gemini/`:** JSONL transcripts are opened strictly for reading, and SQLite session databases are opened via `sqlite3` URI mode `?mode=ro` so existing Antigravity state cannot be modified or locked.
- **Loopback-Only Binding:** The local telemetry HTTP server binds strictly to `127.0.0.1:4599` (never `0.0.0.0`), preventing access from other devices on your network.
