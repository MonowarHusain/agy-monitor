import json
import re
import sqlite3
import subprocess
import threading
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import rumps

GEMINI_DIR = Path.home() / ".gemini"
HISTORY_DB = Path.home() / ".agy-monitor" / "history.db"
PORT = 4599
WINDOW_HOURS = 5
RETENTION_DAYS = 365
SCAN_LOOKBACK_DAYS = 35

_stat_cache = {}
_parsed_cache = {}
_db_lock = threading.Lock()


def parse_timestamp(val):
    if val is None:
        return None
    if isinstance(val, (int, float)):
        if val > 1e12:
            val /= 1000.0
        try:
            return datetime.fromtimestamp(val, tz=timezone.utc).astimezone()
        except Exception:
            return None
    if isinstance(val, str):
        s = val.strip()
        if s.isdigit():
            return parse_timestamp(float(s))
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone()
        except Exception:
            return None
    return None


CACHE_TOKEN_KEYS = (
    "cachedContentTokenCount",
    "cacheReadInputTokens",
    "cachedInputTokens",
    "cache_read_input_tokens",
    "cached_tokens",
    "cache_read_tokens",
)
UNCACHED_SEPARATE_CACHE_KEYS = (
    "cache_read_tokens",
    "cache_read_input_tokens",
    "cacheReadInputTokens",
    "cachedInputTokens",
)


def extract_tokens(obj):
    inp = out = cache = 0
    has_cache_key = False
    separate_cache = False
    if not isinstance(obj, dict):
        return inp, out, cache, has_cache_key, separate_cache
    usage = obj.get("usageMetadata") or obj.get("usage") or obj
    if isinstance(usage, dict):
        inp = int(usage.get("promptTokenCount") or usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
        out = int(usage.get("candidatesTokenCount") or usage.get("output_tokens") or usage.get("completion_tokens") or 0)
        for source in (usage, obj):
            if not isinstance(source, dict):
                continue
            for key in CACHE_TOKEN_KEYS:
                if key in source and source[key] is not None:
                    has_cache_key = True
                    val = int(source[key] or 0)
                    if val > 0 and cache == 0:
                        cache = val
                        separate_cache = key in UNCACHED_SEPARATE_CACHE_KEYS
    return inp, out, cache, has_cache_key, separate_cache


def extract_model(obj):
    if not isinstance(obj, dict):
        return None
    for source in (obj, obj.get("usageMetadata"), obj.get("usage"), obj.get("metadata")):
        if isinstance(source, dict):
            m = source.get("model") or source.get("modelVersion") or source.get("model_name") or source.get("modelId")
            if isinstance(m, str) and m.strip():
                return m.strip()
    return None


def scan_jsonl_file(path: Path):
    try:
        st = path.stat()
    except OSError:
        return []
    key = str(path)
    sig = (st.st_mtime, st.st_size)
    if _stat_cache.get(key) == sig:
        return _parsed_cache.get(key, [])

    events = []
    fallback_dt = datetime.fromtimestamp(st.st_mtime).astimezone()
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(data, dict):
                    continue

                ts = (
                    parse_timestamp(data.get("timestamp"))
                    or parse_timestamp(data.get("created_at"))
                    or parse_timestamp(data.get("createTime"))
                    or parse_timestamp(data.get("time"))
                    or fallback_dt
                )
                role = str(data.get("role") or data.get("type") or data.get("author") or "").lower()
                inp, out, cache, has_cache_key, separate_cache = extract_tokens(data)
                model = extract_model(data)
                is_user = role in ("user", "human", "prompt", "user_message", "user_input")
                is_response = (inp > 0 or out > 0) or role in ("model", "assistant", "planner_response", "response")
                if is_user or is_response:
                    events.append({
                        "ts": ts,
                        "is_user": is_user,
                        "is_response": is_response,
                        "inp": inp,
                        "out": out,
                        "cache": cache,
                        "has_cache_key": has_cache_key,
                        "separate_cache": separate_cache,
                        "model": model,
                    })
    except OSError:
        return []

    _stat_cache[key] = sig
    _parsed_cache[key] = events
    return events


def format_relative_time(dt: datetime, now: datetime) -> str:
    secs = max(0, int((now - dt).total_seconds()))
    if secs < 60:
        return "just now"
    mins = secs // 60
    if mins < 60:
        return f"{mins}m ago"
    hrs = mins // 60
    if hrs < 24:
        return f"{hrs}h ago"
    days = hrs // 24
    return f"{days}d ago"


def extract_session_title(session_dir: Path, transcript_path: Path = None) -> str:
    task_md = session_dir / "task.md"
    if task_md.is_file():
        try:
            for line in task_md.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = line.strip()
                if s.startswith("#"):
                    heading = s.lstrip("#").strip()
                    if heading:
                        return heading[:64]
        except OSError:
            pass

    for meta_path in sorted(session_dir.glob("*.json")):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(meta, dict):
                for key in ("title", "summary", "name", "taskName"):
                    val = meta.get(key)
                    if isinstance(val, str) and val.strip():
                        return val.strip()[:64]
        except Exception:
            continue

    if transcript_path and transcript_path.is_file():
        try:
            with transcript_path.open("r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    role = str(obj.get("role") or obj.get("type") or obj.get("author") or "").lower()
                    if role in ("user", "human", "prompt", "user_message", "user_input"):
                        content = obj.get("content") or obj.get("text") or obj.get("prompt") or ""
                        if isinstance(content, str) and content.strip():
                            cleaned = re.sub(r"</?[A-Z_]+>", " ", content)
                            cleaned = re.sub(r"\s+", " ", cleaned).strip()
                            if cleaned:
                                return cleaned[:64]
        except OSError:
            pass

    return session_dir.name[:64]


def _pick_session_jsonl(session_dir: Path):
    preferred = session_dir / ".system_generated" / "logs" / "transcript.jsonl"
    if preferred.is_file():
        return preferred
    for candidate in sorted(session_dir.rglob("*.jsonl")):
        if "chunks" not in candidate.parts and candidate.name != "transcript_full.jsonl":
            return candidate
    return None


def read_recent_sessions():
    now = datetime.now().astimezone()
    sessions = []
    seen_keys = set()
    if not GEMINI_DIR.exists():
        return sessions

    brain_roots = [
        (GEMINI_DIR / "antigravity" / "brain", "IDE"),
        (GEMINI_DIR / "antigravity-ide" / "brain", "IDE"),
        (GEMINI_DIR / "antigravity-cli" / "brain", "CLI"),
    ]

    for root, source in brain_roots:
        if not root.is_dir():
            continue
        for entry in root.iterdir():
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            seen_keys.add(entry.name)
            transcript = _pick_session_jsonl(entry)
            events = scan_jsonl_file(transcript) if transcript else []
            turns = count_turns(events)
            tokens = sum(e["inp"] + e["out"] for e in events)
            try:
                mtime_dt = datetime.fromtimestamp(
                    (transcript or entry).stat().st_mtime
                ).astimezone()
            except OSError:
                mtime_dt = now
            last_dt = max((e["ts"] for e in events), default=mtime_dt)
            sessions.append({
                "title": extract_session_title(entry, transcript),
                "source": source,
                "turns": turns,
                "tokens": tokens,
                "updated": format_relative_time(last_dt, now),
                "_sort_ts": last_dt.timestamp(),
            })

    # Also inspect any standalone .jsonl parent folders outside brain roots
    for p in GEMINI_DIR.rglob("*.jsonl"):
        if "brain" in p.parts or "chunks" in p.parts or p.name == "transcript_full.jsonl":
            continue
        parent = p.parent
        key = str(parent)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        events = scan_jsonl_file(p)
        if not events:
            continue
        source = "CLI" if any("cli" in part.lower() for part in p.parts) else "IDE"
        last_dt = max(e["ts"] for e in events)
        sessions.append({
            "title": extract_session_title(parent, p),
            "source": source,
            "turns": count_turns(events),
            "tokens": sum(e["inp"] + e["out"] for e in events),
            "updated": format_relative_time(last_dt, now),
            "_sort_ts": last_dt.timestamp(),
        })

    # Fallback read-only SQLite inspection for indexed session titles
    for db_path in GEMINI_DIR.rglob("*.db"):
        stem = db_path.stem
        if stem in seen_keys:
            continue
        source = "CLI" if any("cli" in part.lower() for part in db_path.parts) else "IDE"
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            cur = conn.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = [r[0] for r in cur.fetchall()]
            for tbl in tables:
                if not re.match(r"^[A-Za-z0-9_]+$", tbl):
                    continue
                cur.execute(f"PRAGMA table_info({tbl})")
                cols = [c[1] for c in cur.fetchall()]
                title_col = next((c for c in cols if "title" in c.lower() or "summary" in c.lower() or "name" in c.lower()), None)
                time_col = next((c for c in cols if "time" in c.lower() or "updated" in c.lower() or "created" in c.lower()), None)
                if title_col:
                    q = f"SELECT {title_col}" + (f", {time_col}" if time_col else "") + f" FROM {tbl} LIMIT 10"
                    for row in cur.execute(q):
                        if row[0]:
                            dt = parse_timestamp(row[1]) if len(row) > 1 else None
                            if dt is None:
                                dt = datetime.fromtimestamp(db_path.stat().st_mtime).astimezone()
                            sessions.append({
                                "title": str(row[0])[:64],
                                "source": source,
                                "turns": 0,
                                "tokens": 0,
                                "updated": format_relative_time(dt, now),
                                "_sort_ts": dt.timestamp(),
                            })
            conn.close()
        except Exception:
            continue

    sessions.sort(key=lambda s: s["_sort_ts"], reverse=True)
    return [
        {k: v for k, v in s.items() if k != "_sort_ts"}
        for s in sessions[:10]
    ]


def check_running_processes():
    try:
        out = subprocess.check_output(["ps", "-axo", "comm"], text=True)
        lines = [l.strip().lower() for l in out.splitlines()]
        cli_running = any(l.endswith("/agy") or l == "agy" for l in lines)
        ide_running = any("antigravity" in l for l in lines)
        return cli_running, ide_running
    except Exception:
        return False, False


def count_turns(events):
    user_turns = sum(1 for e in events if e["is_user"])
    if user_turns > 0:
        return user_turns
    return sum(1 for e in events if e.get("is_response") or not e["is_user"])


def _init_history_db(conn: sqlite3.Connection):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_metrics (
            date TEXT PRIMARY KEY,
            turns INTEGER NOT NULL DEFAULT 0,
            inp INTEGER NOT NULL DEFAULT 0,
            out INTEGER NOT NULL DEFAULT 0,
            cache INTEGER NOT NULL DEFAULT 0,
            models_json TEXT NOT NULL DEFAULT '{}',
            updated_at TEXT NOT NULL
        )
        """
    )


def _sync_daily_ledger(day_buckets: dict, now: datetime):
    cutoff_365 = (now - timedelta(days=RETENTION_DAYS - 1)).strftime("%Y-%m-%d")
    updated_str = now.strftime("%Y-%m-%d %H:%M:%S")

    with _db_lock:
        HISTORY_DB.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(HISTORY_DB)
        try:
            _init_history_db(conn)
            for date_str, b in day_buckets.items():
                turns = count_turns(b["events"])
                inp = b["inp"]
                out = b["out"]
                cache = b["cache"]
                if turns == 0 and inp == 0 and out == 0 and cache == 0:
                    continue
                conn.execute(
                    """
                    INSERT INTO daily_metrics (date, turns, inp, out, cache, models_json, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(date) DO UPDATE SET
                        turns = excluded.turns,
                        inp = excluded.inp,
                        out = excluded.out,
                        cache = excluded.cache,
                        models_json = excluded.models_json,
                        updated_at = excluded.updated_at
                    """,
                    (date_str, turns, inp, out, cache, json.dumps(b["models"]), updated_str),
                )
            conn.execute("DELETE FROM daily_metrics WHERE date < ?", (cutoff_365,))
            conn.commit()
            rows = conn.execute(
                "SELECT date, turns, inp, out, cache FROM daily_metrics WHERE date >= ? ORDER BY date ASC",
                (cutoff_365,),
            ).fetchall()
        finally:
            conn.close()

    by_date = {
        r[0]: {
            "date": r[0],
            "turns": int(r[1] or 0),
            "inp": int(r[2] or 0),
            "out": int(r[3] or 0),
            "cache": int(r[4] or 0),
            "tokens": int(r[2] or 0) + int(r[3] or 0),
        }
        for r in rows
    }

    daily_365d = []
    for i in range(RETENTION_DAYS - 1, -1, -1):
        d = (now - timedelta(days=i)).strftime("%Y-%m-%d")
        daily_365d.append(
            by_date.get(
                d,
                {"date": d, "turns": 0, "inp": 0, "out": 0, "cache": 0, "tokens": 0},
            )
        )

    ym_list = []
    y, m = now.year, now.month
    for _ in range(12):
        ym_list.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    ym_list.reverse()

    monthly_map = {
        ym: {
            "month": ym,
            "turns": 0,
            "tokens": 0,
            "inp": 0,
            "out": 0,
            "cache": 0,
            "active_days": 0,
        }
        for ym in ym_list
    }
    for row in by_date.values():
        ym = row["date"][:7]
        if ym in monthly_map:
            entry = monthly_map[ym]
            entry["turns"] += row["turns"]
            entry["tokens"] += row["tokens"]
            entry["inp"] += row["inp"]
            entry["out"] += row["out"]
            entry["cache"] += row["cache"]
            if row["turns"] > 0 or row["tokens"] > 0:
                entry["active_days"] += 1

    monthly_12m = [monthly_map[ym] for ym in ym_list]
    return daily_365d, monthly_12m


def collect_metrics():
    now = datetime.now().astimezone()
    window_start = now - timedelta(hours=WINDOW_HOURS)
    today_str = now.strftime("%Y-%m-%d")
    lookback_start = now - timedelta(days=SCAN_LOOKBACK_DAYS)
    lookback_start_str = lookback_start.strftime("%Y-%m-%d")

    all_events = []
    if GEMINI_DIR.exists():
        for p in GEMINI_DIR.rglob("*.jsonl"):
            try:
                if datetime.fromtimestamp(p.stat().st_mtime).astimezone() >= lookback_start:
                    all_events.extend(scan_jsonl_file(p))
            except OSError:
                continue

    window_events = [e for e in all_events if e["ts"] >= window_start]
    window_turns = count_turns(window_events)
    window_tokens = sum(e["inp"] + e["out"] for e in window_events)
    window_avg_tokens = round(window_tokens / window_turns) if window_turns > 0 else 0

    if window_events:
        oldest = min(e["ts"] for e in window_events)
        reset_at = oldest + timedelta(hours=WINDOW_HOURS)
        rem = max(timedelta(0), reset_at - now)
        total_win_secs = WINDOW_HOURS * 3600
        rem_secs = int(rem.total_seconds())
        elapsed_secs = max(0, total_win_secs - rem_secs)
        window_elapsed_pct = round(min(100.0, max(0.0, (elapsed_secs / total_win_secs) * 100)), 1)
        hrs, rem_sec = divmod(rem_secs, 3600)
        mins = rem_sec // 60
        reset_countdown = f"{hrs}h {mins:02d}m"
        e_hrs, e_rem = divmod(elapsed_secs, 3600)
        e_mins = e_rem // 60
        window_elapsed_str = f"{e_hrs}h {e_mins:02d}m"
        reset_clock = reset_at.strftime("%I:%M %p").lstrip("0")
    else:
        window_elapsed_pct = 0.0
        window_elapsed_str = "0h 00m"
        reset_countdown = "Ready (Full)"
        reset_clock = "—"

    today_events = [e for e in all_events if e["ts"].strftime("%Y-%m-%d") == today_str]
    today_turns = count_turns(today_events)
    today_inp = sum(e["inp"] for e in today_events)
    today_out = sum(e["out"] for e in today_events)
    today_cache = sum(e["cache"] for e in today_events)
    cache_available = today_cache > 0 or any(e.get("has_cache_key") for e in today_events)
    uses_separate_cache = any(e.get("separate_cache") for e in today_events) or today_cache > today_inp
    if today_cache > 0:
        denom = (today_inp + today_cache) if uses_separate_cache else today_inp
        cache_ratio = round((today_cache / denom * 100), 1) if denom > 0 else 0.0
    else:
        cache_ratio = 0.0

    first_active_today = (
        min(e["ts"] for e in today_events).strftime("%I:%M %p").lstrip("0")
        if today_events
        else "—"
    )

    model_buckets = {}
    for e in today_events:
        m = e.get("model")
        if not m:
            continue
        bucket = model_buckets.setdefault(
            m, {"model": m, "turns": 0, "inp": 0, "out": 0, "cache": 0, "tokens": 0}
        )
        bucket["turns"] += 1
        bucket["inp"] += e["inp"]
        bucket["out"] += e["out"]
        bucket["cache"] += e["cache"]
        bucket["tokens"] += e["inp"] + e["out"]
    models_today = sorted(
        model_buckets.values(), key=lambda x: (x["tokens"], x["turns"]), reverse=True
    )

    day_buckets = {}
    for e in all_events:
        d = e["ts"].strftime("%Y-%m-%d")
        if d < lookback_start_str:
            continue
        b = day_buckets.setdefault(
            d, {"events": [], "inp": 0, "out": 0, "cache": 0, "models": {}}
        )
        b["events"].append(e)
        b["inp"] += e["inp"]
        b["out"] += e["out"]
        b["cache"] += e["cache"]
        m = e.get("model")
        if m:
            mb = b["models"].setdefault(m, {"turns": 0, "tokens": 0})
            mb["turns"] += 1
            mb["tokens"] += e["inp"] + e["out"]

    daily_365d, monthly_12m = _sync_daily_ledger(day_buckets, now)
    daily_7d = [
        {"date": item["date"], "turns": item["turns"], "tokens": item["tokens"]}
        for item in daily_365d[-7:]
    ]

    cli_on, ide_on = check_running_processes()
    return {
        "updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "window_turns": window_turns,
        "window_tokens": window_tokens,
        "window_avg_tokens": window_avg_tokens,
        "window_elapsed_pct": window_elapsed_pct,
        "window_elapsed_str": window_elapsed_str,
        "reset_countdown": reset_countdown,
        "reset_clock": reset_clock,
        "today_turns": today_turns,
        "today_inp": today_inp,
        "today_out": today_out,
        "today_cache": today_cache,
        "cache_ratio": cache_ratio,
        "cache_available": cache_available,
        "first_active_today": first_active_today,
        "models_today": models_today,
        "daily_7d": daily_7d,
        "daily_365d": daily_365d,
        "monthly_12m": monthly_12m,
        "cli_running": cli_on,
        "ide_running": ide_on,
        "sessions": read_recent_sessions(),
    }


HTML_PAGE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>ANTIGRAVITY // TELEMETRY</title>
  <style>
    :root {
      --bg: #0b0f14;
      --panel: #121820;
      --panel-2: #18202a;
      --border: #2a3441;
      --text: #e6edf3;
      --muted: #8b949e;
      --accent: #3fb950;
      --accent-2: #58a6ff;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 24px;
      background: var(--bg);
      color: var(--text);
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 13px;
      line-height: 1.45;
    }
    .wrap { max-width: 1080px; margin: 0 auto; }
    header {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      border-bottom: 1px solid var(--border);
      padding-bottom: 14px;
      margin-bottom: 20px;
    }
    h1 { font-size: 15px; margin: 0; letter-spacing: 0.08em; font-weight: 700; }
    .hdr-right { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
    .pill {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 4px 10px;
      border: 1px solid var(--border);
      background: var(--panel);
      border-radius: 4px;
      font-size: 11px;
      color: var(--muted);
    }
    .pill .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--border); }
    .pill.on { color: var(--text); border-color: var(--accent); }
    .pill.on .dot { background: var(--accent); }
    button.btn {
      background: var(--panel-2);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 4px;
      padding: 4px 10px;
      font-family: inherit;
      font-size: 11px;
      cursor: pointer;
    }
    button.btn:hover { border-color: var(--text); }
    .hero {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 18px;
      margin-bottom: 18px;
    }
    .hero-top {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: baseline;
      gap: 10px;
      margin-bottom: 14px;
    }
    .hero-metrics {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 12px;
      margin-bottom: 14px;
    }
    .metric-box {
      background: var(--panel-2);
      border: 1px solid var(--border);
      border-radius: 4px;
      padding: 10px 12px;
    }
    .prog-track {
      width: 100%;
      height: 10px;
      background: var(--panel-2);
      border: 1px solid var(--border);
      border-radius: 4px;
      overflow: hidden;
      margin-bottom: 8px;
    }
    .prog-fill {
      height: 100%;
      background: var(--accent);
      transition: width 0.25s ease;
    }
    .prog-meta {
      display: flex;
      justify-content: space-between;
      font-size: 11px;
      color: var(--muted);
      margin-bottom: 10px;
    }
    .caption {
      font-size: 11px;
      color: var(--muted);
      border-top: 1px solid var(--border);
      padding-top: 10px;
      margin: 0;
    }
    .grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; margin-bottom: 18px; }
    @media (max-width: 760px) { .grid { grid-template-columns: 1fr; } }
    .card { background: var(--panel); border: 1px solid var(--border); border-radius: 6px; padding: 14px; }
    .split-bar {
      display: flex;
      width: 100%;
      height: 8px;
      border-radius: 4px;
      overflow: hidden;
      background: var(--panel-2);
      border: 1px solid var(--border);
      margin-top: 10px;
    }
    .split-in { background: var(--accent-2); height: 100%; }
    .split-out { background: var(--accent); height: 100%; }
    .split-legend {
      display: flex;
      justify-content: space-between;
      font-size: 11px;
      color: var(--muted);
      margin-top: 5px;
    }
    .model-list { display: flex; flex-direction: column; gap: 6px; margin-top: 10px; }
    .model-row {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      padding: 5px 8px;
      background: var(--panel-2);
      border: 1px solid var(--border);
      border-radius: 4px;
      font-size: 11px;
    }
    .model-name { color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .model-meta { color: var(--muted); white-space: nowrap; }
    .label { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 6px; }
    .val { font-size: 22px; font-weight: 700; }
    .sub { color: var(--muted); font-size: 11px; margin-top: 4px; }
    .section { background: var(--panel); border: 1px solid var(--border); border-radius: 6px; padding: 16px; margin-bottom: 18px; }
    .sec-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 10px; }
    .seg { display: inline-flex; border: 1px solid var(--border); border-radius: 4px; overflow: hidden; background: var(--panel-2); }
    .seg button {
      border: 0;
      background: transparent;
      color: var(--muted);
      padding: 4px 10px;
      font-family: inherit;
      font-size: 11px;
      cursor: pointer;
    }
    .seg button + button { border-left: 1px solid var(--border); }
    .seg button.active { background: var(--border); color: var(--text); font-weight: 700; }
    .bars { display: flex; align-items: flex-end; gap: 12px; height: 140px; padding-top: 16px; }
    .bars.compact { gap: 4px; }
    .bar-col { flex: 1; display: flex; flex-direction: column; align-items: center; gap: 6px; min-width: 0; }
    .bar { width: 100%; max-width: 48px; background: var(--accent); border-radius: 3px 3px 0 0; min-height: 4px; }
    .bars.compact .bar { max-width: none; }
    .bar.tokens { background: var(--accent-2); }
    .bar-tick { color: var(--muted); font-size: 10px; height: 14px; line-height: 14px; white-space: nowrap; }
    .yr-summary {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 10px;
      margin-bottom: 12px;
      padding: 10px;
      background: var(--panel-2);
      border: 1px solid var(--border);
      border-radius: 4px;
    }
    @media (max-width: 760px) { .yr-summary { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
    .yr-stat .label { margin-bottom: 2px; }
    .yr-val { font-size: 15px; font-weight: 700; }
    .src-badge {
      display: inline-block;
      padding: 2px 6px;
      border: 1px solid var(--border);
      border-radius: 3px;
      font-size: 10px;
      font-weight: 700;
      color: var(--muted);
    }
    .src-badge.cli { border-color: var(--accent-2); color: var(--accent-2); }
    .src-badge.ide { border-color: var(--accent); color: var(--accent); }
    table { width: 100%; border-collapse: collapse; }
    th, td { text-align: left; padding: 8px; border-bottom: 1px solid var(--border); }
    th { color: var(--muted); font-size: 11px; text-transform: uppercase; }
    td.num, th.num { text-align: right; white-space: nowrap; }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>◈ ANTIGRAVITY // TELEMETRY</h1>
      <div class="hdr-right" id="header-status"></div>
    </header>

    <section class="hero" id="window-hero"></section>

    <div class="grid" id="kpi-grid"></div>

    <div class="section">
      <div class="sec-head">
        <div class="label" id="activity-title" style="margin:0">7-Day Activity</div>
        <div class="hdr-right">
          <div class="seg" role="group" aria-label="Activity range">
            <button type="button" id="btn-7d" class="active" onclick="setChartRange('7d')">7D</button>
            <button type="button" id="btn-30d" onclick="setChartRange('30d')">30D</button>
            <button type="button" id="btn-1y" onclick="setChartRange('1y')">1Y</button>
          </div>
          <div class="seg" role="group" aria-label="Activity metric">
            <button type="button" id="btn-turns" class="active" onclick="setChartMode('turns')">Turns</button>
            <button type="button" id="btn-tokens" onclick="setChartMode('tokens')">Tokens</button>
          </div>
        </div>
      </div>
      <div id="yearly-summary" style="display:none"></div>
      <div class="bars" id="chart"></div>
    </div>

    <div class="section">
      <div class="label">Recent Sessions (~/.gemini)</div>
      <table>
        <thead>
          <tr>
            <th>Session</th>
            <th>Source</th>
            <th class="num">Turns</th>
            <th class="num">Tokens</th>
            <th class="num">Last Active</th>
          </tr>
        </thead>
        <tbody id="sessions-body"></tbody>
      </table>
    </div>
  </div>

  <script>
    function esc(s) {
      return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    }

    function fmtCompact(n) {
      const v = Number(n || 0);
      if (v >= 1_000_000) return (v / 1_000_000).toFixed(2).replace(/\.00$/, '') + 'M';
      if (v >= 10_000) return Math.round(v / 1_000) + 'K';
      if (v >= 1_000) return (v / 1_000).toFixed(1).replace(/\.0$/, '') + 'K';
      return String(v);
    }

    let chartMode = 'turns';
    let chartRange = '7d';
    let lastData = null;

    function setChartMode(mode) {
      chartMode = mode === 'tokens' ? 'tokens' : 'turns';
      document.getElementById('btn-turns').classList.toggle('active', chartMode === 'turns');
      document.getElementById('btn-tokens').classList.toggle('active', chartMode === 'tokens');
      renderChart();
    }

    function setChartRange(range) {
      chartRange = ['7d', '30d', '1y'].includes(range) ? range : '7d';
      document.getElementById('btn-7d').classList.toggle('active', chartRange === '7d');
      document.getElementById('btn-30d').classList.toggle('active', chartRange === '30d');
      document.getElementById('btn-1y').classList.toggle('active', chartRange === '1y');
      renderChart();
    }

    function renderChart() {
      if (!lastData) return;
      const key = chartMode;
      const titleEl = document.getElementById('activity-title');
      const summaryEl = document.getElementById('yearly-summary');
      const chartEl = document.getElementById('chart');

      const d365 = lastData.daily_365d || [];
      let rows = [];
      let isCompact = false;

      if (chartRange === '1y') {
        titleEl.textContent = '1-Year Activity (Monthly Rollup)';
        rows = lastData.monthly_12m || [];

        const totalPrompts = d365.reduce((acc, x) => acc + (x.turns || 0), 0);
        const totalTokens = d365.reduce((acc, x) => acc + (x.tokens || 0), 0);
        const activeDays = d365.filter(x => (x.turns || 0) > 0 || (x.tokens || 0) > 0).length;
        let peak = null;
        for (const x of d365) {
          if (!peak || (x[key] || 0) > (peak[key] || 0)) peak = x;
        }
        const peakVal = peak && (peak[key] || 0) > 0
          ? `${esc(peak.date)} (${chartMode === 'tokens' ? fmtCompact(peak.tokens) : peak.turns + 't'})`
          : '—';

        summaryEl.style.display = 'block';
        summaryEl.innerHTML = `
          <div class="yr-summary">
            <div class="yr-stat"><div class="label">Total Prompts (1Y)</div><div class="yr-val">${totalPrompts.toLocaleString()}</div></div>
            <div class="yr-stat"><div class="label">Total Tokens (1Y)</div><div class="yr-val" title="${totalTokens.toLocaleString()} tokens">${fmtCompact(totalTokens)}</div></div>
            <div class="yr-stat"><div class="label">Active Days</div><div class="yr-val">${activeDays} / 365</div></div>
            <div class="yr-stat"><div class="label">Peak Day</div><div class="yr-val">${peakVal}</div></div>
          </div>
        `;
      } else {
        summaryEl.style.display = 'none';
        summaryEl.innerHTML = '';
        if (chartRange === '30d') {
          titleEl.textContent = '30-Day Activity';
          rows = d365.length ? d365.slice(-30) : (lastData.daily_7d || []);
          isCompact = true;
        } else {
          titleEl.textContent = '7-Day Activity';
          rows = d365.length ? d365.slice(-7) : (lastData.daily_7d || []);
        }
      }

      chartEl.classList.toggle('compact', isCompact);
      const maxVal = Math.max(1, ...rows.map(x => x[key] || 0));

      chartEl.innerHTML = rows.map((x, idx) => {
        const val = x[key] || 0;
        const h = Math.max(4, Math.round((val / maxVal) * 90));
        const rawDate = x.month || x.date || '';
        const valText = chartMode === 'tokens' ? fmtCompact(val) : String(val);

        let topLabel = valText;
        let bottomLabel = chartRange === '1y' ? rawDate : rawDate.slice(5);
        if (isCompact) {
          const isPeak = val > 0 && val === maxVal;
          topLabel = isPeak ? valText : '';
          const showTick = idx === 0 || idx === rows.length - 1 || idx % 7 === 0;
          bottomLabel = showTick ? rawDate.slice(5) : '';
        }

        const extraTip = chartRange === '1y' ? ` · ${x.active_days || 0} active days` : '';
        return `
          <div class="bar-col" title="${esc(rawDate)}: ${x.turns} turns · ${x.tokens.toLocaleString()} tokens${extraTip}">
            <div class="bar-tick">${esc(topLabel)}</div>
            <div class="bar ${chartMode === 'tokens' ? 'tokens' : ''}" style="height:${h}px"></div>
            <div class="bar-tick">${esc(bottomLabel)}</div>
          </div>
        `;
      }).join('');
    }

    async function refresh() {
      const res = await fetch('/api/stats');
      const d = await res.json();
      lastData = d;

      document.getElementById('header-status').innerHTML = `
        <span class="pill ${d.cli_running ? 'on' : ''}"><span class="dot"></span>CLI: ${d.cli_running ? 'ACTIVE' : 'IDLE'}</span>
        <span class="pill ${d.ide_running ? 'on' : ''}"><span class="dot"></span>IDE: ${d.ide_running ? 'ACTIVE' : 'IDLE'}</span>
        <span class="pill">SYNC: ${esc(d.updated_at)}</span>
        <button class="btn" type="button" onclick="refresh()">Refresh</button>
      `;

      const winActive = d.window_turns > 0;
      const pct = Math.min(100, Math.max(0, Number(d.window_elapsed_pct || 0)));
      document.getElementById('window-hero').innerHTML = `
        <div class="hero-top">
          <div class="label" style="margin:0">5-Hour Rolling Quota Window</div>
          <span class="pill ${winActive ? 'on' : ''}">${winActive ? 'ACTIVE WINDOW' : 'READY (FULL)'}</span>
        </div>
        <div class="hero-metrics">
          <div class="metric-box">
            <div class="label">Window Turns</div>
            <div class="val">${d.window_turns}</div>
            <div class="sub">Prompts in trailing 5h</div>
          </div>
          <div class="metric-box">
            <div class="label">Avg Tokens / Turn</div>
            <div class="val">${(d.window_avg_tokens || 0).toLocaleString()}</div>
            <div class="sub">${(d.window_tokens || 0).toLocaleString()} window tokens</div>
          </div>
          <div class="metric-box">
            <div class="label">Next Quota Recovery</div>
            <div class="val">${esc(d.reset_countdown)}</div>
            <div class="sub">Clock: ${esc(d.reset_clock)}</div>
          </div>
        </div>
        <div class="prog-track" aria-label="5-hour window elapsed progress">
          <div class="prog-fill" style="width:${pct}%"></div>
        </div>
        <div class="prog-meta">
          <span>Elapsed: ${esc(d.window_elapsed_str || '0h 00m')} (${pct}%)</span>
          <span>Remaining: ${esc(d.reset_countdown)}</span>
        </div>
        <p class="caption">Rolling 5-hour quota window: each prompt automatically recovers its quota slot 5 hours after it was sent, freeing capacity as your oldest turn ages out.</p>
      `;

      const totalTok = (d.today_inp || 0) + (d.today_out || 0);
      const inPct = totalTok > 0 ? Math.round((d.today_inp / totalTok) * 1000) / 10 : 0;
      const outPct = totalTok > 0 ? Math.round((100 - inPct) * 10) / 10 : 0;
      const modelsHtml = (d.models_today && d.models_today.length)
        ? `<div class="model-list">${d.models_today.map(m => `
            <div class="model-row" title="${m.tokens.toLocaleString()} tokens (${m.inp.toLocaleString()} in / ${m.out.toLocaleString()} out)">
              <span class="model-name">${esc(m.model)}</span>
              <span class="model-meta">${m.turns}t · ${fmtCompact(m.tokens)}</span>
            </div>`).join('')}</div>`
        : '<div class="sub">No active models logged today</div>';

      const cacheVal = d.cache_available ? `${d.cache_ratio}%` : 'N/A';
      const cacheSub = d.cache_available
        ? `<span title="${d.today_cache.toLocaleString()} cached tokens">${fmtCompact(d.today_cache)} (${d.today_cache.toLocaleString()}) cached</span>`
        : 'Cache counters absent in local logs';

      document.getElementById('kpi-grid').innerHTML = `
        <div class="card">
          <div class="label">Today's Prompts</div>
          <div class="val">${d.today_turns}</div>
          <div class="sub">First active: ${esc(d.first_active_today || '—')}</div>
          <div class="sub">Active models today: ${(d.models_today || []).length}</div>
        </div>
        <div class="card">
          <div class="label">Today's Tokens</div>
          <div class="val" title="${totalTok.toLocaleString()} exact tokens">${fmtCompact(totalTok)}</div>
          <div class="sub" title="Input: ${d.today_inp.toLocaleString()} · Output: ${d.today_out.toLocaleString()}">
            In: ${fmtCompact(d.today_inp)} (${d.today_inp.toLocaleString()}) · Out: ${fmtCompact(d.today_out)} (${d.today_out.toLocaleString()})
          </div>
          <div class="split-bar" title="Input ${inPct}% vs Output ${outPct}%">
            <div class="split-in" style="width:${inPct}%"></div>
            <div class="split-out" style="width:${outPct}%"></div>
          </div>
          <div class="split-legend">
            <span>Input ${inPct}%</span>
            <span>Output ${outPct}%</span>
          </div>
        </div>
        <div class="card">
          <div class="label">Prompt Cache &amp; Models</div>
          <div class="val">${cacheVal}</div>
          <div class="sub">${cacheSub}</div>
          ${modelsHtml}
        </div>
      `;

      renderChart();

      document.getElementById('sessions-body').innerHTML = (d.sessions && d.sessions.length)
        ? d.sessions.map(s => `
            <tr>
              <td>${esc(s.title)}</td>
              <td><span class="src-badge ${s.source === 'CLI' ? 'cli' : 'ide'}">${esc(s.source || 'IDE')}</span></td>
              <td class="num">${s.turns ?? 0}</td>
              <td class="num" title="${(s.tokens || 0).toLocaleString()} tokens">${fmtCompact(s.tokens || 0)}</td>
              <td class="num">${esc(s.updated || '—')}</td>
            </tr>`).join('')
        : '<tr><td colspan="5" style="color:#8b949e">No local sessions indexed yet.</td></tr>';
    }
    refresh();
    setInterval(refresh, 15000);
  </script>
</body>
</html>
"""


class TelemetryHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/api/stats":
            data = collect_metrics()
            payload = json.dumps(data).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        else:
            body = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, format, *args):
        return


def start_web_server():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), TelemetryHandler)
    server.serve_forever()


class AgyMenuBarApp(rumps.App):
    def __init__(self):
        super().__init__("◈ --", quit_button=None)
        self.window_item = rumps.MenuItem("5h Window: Scanning...")
        self.reset_item = rumps.MenuItem("Window Reset: --")
        self.today_item = rumps.MenuItem("Today: --")
        self.tokens_item = rumps.MenuItem("Tokens: --")
        self.proc_item = rumps.MenuItem("Status: --")
        self.menu = [
            self.window_item,
            self.reset_item,
            rumps.separator,
            self.today_item,
            self.tokens_item,
            self.proc_item,
            rumps.separator,
            rumps.MenuItem("Open Telemetry Dashboard", callback=self.open_dashboard),
            rumps.MenuItem("Refresh Now", callback=self.manual_refresh),
            rumps.separator,
            rumps.MenuItem("Quit", callback=rumps.quit_application),
        ]
        self.refresh_ui()

    @rumps.timer(15)
    def on_tick(self, _):
        self.refresh_ui()

    def manual_refresh(self, _):
        self.refresh_ui()

    def open_dashboard(self, _):
        webbrowser.open(f"http://127.0.0.1:{PORT}")

    def refresh_ui(self):
        s = collect_metrics()
        if s["window_turns"] > 0:
            self.title = f"◈ {s['window_turns']}t · {s['reset_countdown']}"
        else:
            self.title = "◈ Ready"

        self.window_item.title = f"5h Rolling Window: {s['window_turns']} turns"
        self.reset_item.title = f"Next Window Reset: {s['reset_countdown']} ({s['reset_clock']})"
        self.today_item.title = f"Today's Prompts: {s['today_turns']}"
        self.tokens_item.title = f"Today's Tokens: {s['today_inp'] + s['today_out']:,} ({s['cache_ratio']}% cached)"
        cli_tag = "ON" if s["cli_running"] else "OFF"
        ide_tag = "ON" if s["ide_running"] else "OFF"
        self.proc_item.title = f"Processes — CLI: {cli_tag} | IDE: {ide_tag}"


if __name__ == "__main__":
    t = threading.Thread(target=start_web_server, daemon=True)
    t.start()
    AgyMenuBarApp().run()