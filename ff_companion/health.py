"""health.py - Monday "cron health" notification: did last week's scheduled runs all happen and finish cleanly?
READ-ONLY and offline: it only reads data/logs/weekly_*.log (no ESPN requests, no transactions).
Each Monday it looks back over the previous Mon-Sun week and checks that every expected scheduled run has a log header and a final
"STATUS: OK ..." line. It sends one notification: all clean, or which runs failed / never ran (a stopped cron job shows up as "never ran").
Sent at most once per week (state in data/reports/health_state.json), and not marked as sent when notifications are not configured.
Runs from the existing daily claims job on Mondays, and the waivers job on Tuesdays as a catch-up if Monday's never fired, so it needs no cron line of its own.
Configure the expected schedule in config.json:  "health": {"enabled": true, "schedule": [{"mode": "waivers", "days": ["Tue"]}, ...]}
Usage: python -m ff_companion.health [--no-push] [--today YYYY-MM-DD]     (--no-push: print only, no notification, no state write)"""
import json, re, sys
from datetime import date, datetime, timedelta
from .config import CFG
from .espn_common import LOGDIR, REPORTS, log_to

HEALTH = CFG.get("health") or {}
ENABLED = bool(HEALTH.get("enabled", True))
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
DEFAULT_SCHEDULE = [{"mode": "waivers", "days": ["Tue"]}, {"mode": "lineups", "days": ["Thu"]},
                    {"mode": "sunday", "days": ["Sun"]}, {"mode": "claims", "days": DAYS}]
STATE = REPORTS / "health_state.json"
HDR = re.compile(r"^===== (\d{4}-\d{2}-\d{2}) \d{2}:\d{2}:\d{2} \S+ (?:\S*weekly(?:\.sh|\.py)? mode=|weekly\.sh )(\S+)")
STAT = re.compile(r"STATUS: (.*)$")

def log(m): print(m)

def schedule(cfg=None):
    """Normalize the configured schedule into [(mode, {weekday numbers})]; bad entries are ignored."""
    out = []
    for e in (cfg if cfg is not None else HEALTH.get("schedule")) or DEFAULT_SCHEDULE:
        try:
            days = {DAYS.index(str(d)[:3].title()) for d in e["days"]}
            if e["mode"] and days: out.append((str(e["mode"]), days))
        except Exception: continue
    return out

def parse_runs(texts):
    """log file texts -> {(date, mode): [status strings]}; a run header with no STATUS line maps to []."""
    runs = {}
    for t in texts:
        cur = None
        for line in t.splitlines():
            m = HDR.match(line)
            if m: cur = (m.group(1), m.group(2)); runs.setdefault(cur, []); continue
            s = STAT.search(line)
            if s and cur: runs[cur].append(s.group(1).strip())
    return runs

def week_window(today):
    mon = today - timedelta(days=today.weekday())
    return mon - timedelta(days=7), mon - timedelta(days=1), mon

def check_week(runs, today, sched=None, first_day=None):
    sched = sched if sched is not None else schedule()
    start, end, _ = week_window(today)
    ok, failed, missing = [], [], []
    d = start
    while d <= end:
        if first_day is None or d >= first_day:
            for mode, days in sched:
                if d.weekday() not in days: continue
                label = f"{mode} {DAYS[d.weekday()]}"
                sts = runs.get((d.isoformat(), mode))
                if sts is None: missing.append(label)
                elif not sts: failed.append(label + " (no result)")
                elif sts[-1].startswith("OK"): ok.append(label)
                else: failed.append(f"{label} ({sts[-1][:40]})")
        d += timedelta(days=1)
    return {"window": (start, end), "ok": ok, "failed": failed, "missing": missing}

def health_text(r):
    n = len(r["ok"]) + len(r["failed"]) + len(r["missing"])
    if not n: return ""
    s, e = r["window"]
    span = f"{s:%b} {s.day}-{e:%b} {e.day}"
    if not r["failed"] and not r["missing"]:
        return f"Cron health {span}: all {n} scheduled runs ran cleanly."
    parts = []
    if r["missing"]: parts.append("STOPPED/never ran: " + ", ".join(r["missing"][:6]))
    if r["failed"]: parts.append("problems: " + "; ".join(r["failed"][:4]))
    return f"Cron health {span}: {len(r['ok'])}/{n} ran cleanly. WARNING - " + " | ".join(parts)

def _state():
    try: return json.loads(STATE.read_text())
    except Exception: return {}

def run(push=True, today=None):
    if not ENABLED: return 0
    today = today or date.today()
    if push and today.weekday() not in (0, 1): return 0          # Monday push; Tuesday only as a catch-up
    key = week_window(today)[2].isoformat()
    if push and _state().get("week") == key: log(f"health: {key} already sent"); return 0
    files = sorted(LOGDIR.glob("weekly_*.log"))
    first = None
    if files:
        try: first = datetime.strptime(files[0].stem.split("_")[1], "%Y%m%d").date()
        except Exception: first = None
    txt = health_text(check_week(parse_runs([f.read_text(errors="replace") for f in files]), today, first_day=first))
    if not txt: log("health: nothing expected in the window"); return 0
    log(txt)
    if push:
        from .notify import notify
        res = notify("Cron health", txt)
        if "disabled" not in res and "failed" not in res:
            REPORTS.mkdir(parents=True, exist_ok=True); STATE.write_text(json.dumps({"week": key}))
        elif "failed" in res: return 1
    return 0

if __name__ == "__main__":
    a = sys.argv[1:]
    t = datetime.strptime(a[a.index("--today") + 1], "%Y-%m-%d").date() if "--today" in a else None
    sys.exit(run(push="--no-push" not in a, today=t))
