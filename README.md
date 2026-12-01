# agy-monitor

[![Platform](https://img.shields.io/badge/platform-macOS-0d1117?style=flat-square&logo=apple)](#installation-on-macos)
[![Python](https://img.shields.io/badge/python-3.9%2B-3fb950?style=flat-square&logo=python&logoColor=white)](#installation-on-macos)
[![Dashboard](https://img.shields.io/badge/dashboard-127.0.0.1%3A4599-161b22?style=flat-square)](#local-api-reference)

**`agy-monitor`** is a purpose-built, local-first macOS menu bar indicator and web telemetry dashboard for **Google Antigravity CLI (`agy`)** and **Antigravity IDE**. It tracks rolling 5-hour usage windows, prompt turns, token consumption, prompt cache hit rates, up to 1 year (365 days) of historical activity trends, live process status, and recent local sessions directly from `~/.gemini/`.

**Live Showcase:** [https://monowarhusain.github.io/agy-monitor/](https://monowarhusain.github.io/agy-monitor/) · **Repository:** [https://github.com/MonowarHusain/agy-monitor](https://github.com/MonowarHusain/agy-monitor)

---

## Preview

### macOS Menu Bar Widget
<p align="center">
  <img src="assets/menubar-dropdown.png" alt="agy-monitor macOS Menu Bar Dropdown" width="300" />
</p>

### Local Telemetry Dashboard ([`http://127.0.0.1:4599`](http://127.0.0.1:4599))
| 7-Day Activity (Turns View) | 7-Day Activity (Tokens View) |
| :---: | :---: |
| <img src="assets/dashboard-turns.jpg" alt="Telemetry Dashboard Turns View" width="415" /> | <img src="assets/dashboard-tokens.jpg" alt="Telemetry Dashboard Tokens View" width="415" /> |

---

## Key Features

- **Native macOS Menu Bar Ticker & Dropdown:** Displays live rolling-window status (`◈ <turns>t · <countdown>`, or `◈ Ready` when idle) in the macOS menu bar with a native dropdown menu showing window turns, exact reset time, daily prompt/token totals, `CLI` / `IDE` process status, and one-click dashboard launch.
- **High-Contrast Telemetry Dashboard (`127.0.0.1:4599`):** Utilitarian dark-mode UI (`◈ ANTIGRAVITY // TELEMETRY`) with live `CLI` / `IDE` status pills, a manual **Refresh** button, last-synced timestamp, and 15-second auto-refresh.
- **5-Hour Rolling Quota Window Hero:** Displays active window turns, average tokens per turn, a horizontal elapsed-vs-remaining progress bar, exact reset countdown + local clock time, and a plain-English explanation of rolling 5-hour quota recovery.
- **Today's Usage 3-Column KPI Grid:**
  - **Today's Prompts** with first-active timestamp and active model count.
  - **Today's Tokens** formatted compactly (`1.64M`, `449K`, with exact figures in subtitles/tooltips) plus a two-tone **Input % vs. Output %** split bar.
  - **Prompt Cache & Models** displaying cache hit rate (`N/A` when cache counters are absent in local logs) alongside per-model turn and token breakdowns for today.
- **Interactive Historical Activity (`7D` / `30D` / `1Y`) & Recent Sessions:** View **up to 1 year (365 days) of historical telemetry data** across **`7D`**, **`30D`**, and **`1Y`** range views with **Turns** and **Tokens** toggles—rendering 7 daily bars (`7D`), 30 compact daily bars (`30D`), or 12 trailing monthly bars (`YYYY-MM`) with a 1-year summary bar (Total Prompts, Total Tokens, Active Days, Peak Day)—plus a **Recent Sessions** table (`Session`, `Source`, `Turns`, `Tokens`, `Last Active`) indexed from `~/.gemini`.
- **Persistent 365-Day SQLite Ledger (`~/.agy-monitor/history.db`):** Upserts daily rollups from the last 35 days of `.jsonl` transcripts into a local `daily_metrics` SQLite table and retains 365 days of history beyond `~/.gemini/`'s 30-day sweep.

---

## How It Works (Architecture)

`agy-monitor` runs as a single lightweight Python process (`monitor.py`) with zero external dependencies beyond `rumps` and `pyobjc-framework-Cocoa`:

1. **Incremental JSONL Log Scanning (`~/.gemini/**/*.jsonl`)**
   - Recursively inspects `.jsonl` files under `~/.gemini/` modified within the last **35 days** (capturing logs before `~/.gemini/`'s 30-day retention sweep).
   - Uses an in-memory `(st_mtime, st_size)` stat cache (`_stat_cache` / `_parsed_cache`) so unchanged files are never re-parsed on subsequent 15-second ticks.
   - Unifies turn counting (`user_turns if user_turns > 0 else response_turns`) across the 5-hour window, daily totals, and all daily/monthly chart buckets.
   - Normalizes timestamps (`timestamp`, `created_at`, `createTime`, `time`, or file `mtime` fallback), user turn roles (`user`, `human`, `prompt`, `user_message`, `user_input`), `model` identifiers, and extended cache token fields (`cachedContentTokenCount`, `cacheReadInputTokens`, `cachedInputTokens`, `cache_read_input_tokens`, `cached_tokens`, `cache_read_tokens`).
2. **365-Day SQLite Rollup Ledger (`~/.agy-monitor/history.db`)**
   - Maintains a `daily_metrics` table (`date`, `turns`, `inp`, `out`, `cache`, `models_json`, `updated_at`) protected by a thread lock, upserting aggregated daily counts and pruning rows older than 365 days.
   - Builds `daily_365d` (365 contiguous days) and `monthly_12m` (12 trailing `YYYY-MM` months) directly from the persistent ledger.
3. **Local Brain Session Indexing & Read-Only SQLite Inspection**
   - Scans session directories under `~/.gemini/antigravity/brain/`, `~/.gemini/antigravity-ide/brain/`, and `~/.gemini/antigravity-cli/brain/` (plus standalone `.jsonl` folders and read-only `?mode=ro` `.db` files).
   - Extracts clean session titles from `task.md` headings, metadata JSON, `USER_INPUT` prompts, or folder names, along with `CLI`/`IDE` source, turn count, token total, and relative last-active timestamps (`5m ago`, `2h ago`).
4. **Live Process Detection (`ps -axo comm`)**
   - Inspects running macOS command names via `ps -axo comm` to report whether `agy` CLI (`agy` / `.../agy`) and Antigravity IDE (`antigravity`) are currently running.
5. **Dual-Loop Runtime (`ThreadingHTTPServer` + `rumps`)**
   - Spawns a daemon thread running Python's `ThreadingHTTPServer` bound strictly to `127.0.0.1:4599` to serve the dashboard HTML (`GET /`) and telemetry JSON (`GET /api/stats`).
   - Runs `AgyMenuBarApp` (`rumps.App`) on the main Cocoa thread with a `@rumps.timer(15)` refresh loop.

---

## Metric Guide

| Metric | Source & Calculation | What It Represents |
| :--- | :--- | :--- |
| **5h Rolling Window** | Unified turn count (`user_turns if user_turns > 0 else response_turns`) inside `[now - 5h, now]` from `~/.gemini/**/*.jsonl`; reset is `oldest_event_in_window + 5h`. | Current activity load inside a rolling 5-hour window, elapsed vs. remaining progress, average tokens per turn, and exact local recovery time. Shows `Ready (Full)` when no turns fall within the last 5 hours. |
| **Today's Prompts** | Unified turn count whose local date matches today (`YYYY-MM-DD`), plus `first_active_today`. | Total prompt turns recorded since local midnight alongside the time of your first logged turn today. |
| **Input vs. Output Tokens** | Sum of `promptTokenCount` / `input_tokens` / `prompt_tokens` (`today_inp`) and `candidatesTokenCount` / `output_tokens` / `completion_tokens` (`today_out`) for today. | Volume of context sent into Antigravity models (**Input**) versus tokens generated back (**Output**), visualized with compact totals and a two-tone percentage split bar. |
| **Prompt Cache Hit % & Models** | Cache ratio computed from `cachedContentTokenCount`, `cacheReadInputTokens`, `cachedInputTokens`, `cache_read_input_tokens`, `cached_tokens`, or `cache_read_tokens`; shows `N/A` if cache counters are absent. | Percentage of input context served from prompt cache rather than re-processed, paired with a per-model turn and token summary (`models_today`). |
| **Historical Activity (`7D` / `30D` / `1Y`)** | Daily rollups persisted in `~/.agy-monitor/history.db` (`daily_365d`) and aggregated into 12 trailing months (`monthly_12m`). | **Up to 1 year (365 days) of historical telemetry data**, viewable across **`7D`**, **`30D`**, and **`1Y`** range views with **Turns** and **Tokens** toggles. |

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
  "updated_at": "2026-12-01 21:35:00",
  "window_turns": 20,
  "window_tokens": 2209300,
  "window_avg_tokens": 110465,
  "window_elapsed_pct": 45.6,
  "window_elapsed_str": "2h 16m",
  "reset_countdown": "2h 43m",
  "reset_clock": "12:17 AM",
  "today_turns": 20,
  "today_inp": 1541433,
  "today_out": 521581,
  "today_cache": 14486173,
  "cache_ratio": 90.4,
  "cache_available": true,
  "first_active_today": "7:17 PM",
  "models_today": [
    {
      "model": "gemini-4-hydrogen-high",
      "turns": 337,
      "inp": 1541433,
      "out": 521581,
      "cache": 14486173,
      "tokens": 2063014
    }
  ],
  "daily_7d": [
    { "date": "2026-11-25", "turns": 0, "tokens": 0 },
    { "date": "2026-11-26", "turns": 102, "tokens": 16271706 },
    { "date": "2026-11-27", "turns": 12, "tokens": 3322654 },
    { "date": "2026-11-28", "turns": 24, "tokens": 2332326 },
    { "date": "2026-11-29", "turns": 36, "tokens": 7525474 },
    { "date": "2026-11-30", "turns": 0, "tokens": 0 },
    { "date": "2026-12-01", "turns": 28, "tokens": 3290566 }
  ],
  "daily_365d": [
    { "date": "2025-12-02", "turns": 0, "inp": 0, "out": 0, "cache": 0, "tokens": 0 },
    { "date": "2026-12-01", "turns": 28, "inp": 2645316, "out": 645250, "cache": 22600829, "tokens": 3290566 }
  ],
  "monthly_12m": [
    { "month": "2026-01", "turns": 0, "tokens": 0, "inp": 0, "out": 0, "cache": 0, "active_days": 0 },
    { "month": "2026-11", "turns": 997, "tokens": 274239652, "inp": 239451290, "out": 34788362, "cache": 7066789186, "active_days": 21 },
    { "month": "2026-12", "turns": 28, "tokens": 3290566, "inp": 2645316, "out": 645250, "cache": 22600829, "active_days": 1 }
  ],
  "cli_running": true,
  "ide_running": true,
  "sessions": [
    {
      "title": "Refactor API client retry logic",
      "source": "IDE",
      "turns": 2,
      "tokens": 170445,
      "updated": "just now"
    }
  ]
}
```

---

## Privacy & Security

- **Zero External Network Calls:** `agy-monitor` never phones home, sends analytics, or makes outbound HTTP requests. All data stays on your Mac.
- **Read-Only Access to `~/.gemini/`:** JSONL transcripts are opened strictly for reading, and SQLite session databases are opened via `sqlite3` URI mode `?mode=ro` so existing Antigravity state cannot be modified or locked.
- **Loopback-Only Binding:** The local telemetry HTTP server binds strictly to `127.0.0.1:4599` (never `0.0.0.0`), preventing access from other devices on your network.
