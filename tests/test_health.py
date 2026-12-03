"""Offline tests for the weekly cron health check (no network, no cookies). Run: python -m tests.test_health"""
from datetime import date
from ff_companion.health import parse_runs, check_week, health_text, week_window, schedule, DEFAULT_SCHEDULE

def mk(entries, py=False):
    out = []
    for d, mode, st in entries:
        out.append(f"===== {d} 08:00:00 EST ff_companion.weekly mode={mode} =====" if py else f"===== {d} 08:00:00 EST weekly.sh {mode} =====")
        out.append("noise")
        if st: out.append(f"{d} 08:00:01 EST STATUS: {st}")
    return "\n".join(out)

DAYS = [("2026-11-23", "claims"), ("2026-11-24", "waivers"), ("2026-11-24", "claims"), ("2026-11-25", "claims"), ("2026-11-26", "lineups"),
        ("2026-11-26", "claims"), ("2026-11-27", "claims"), ("2026-11-28", "claims"), ("2026-11-29", "claims"), ("2026-11-29", "sunday")]

def week(skip=(), bad=None, py=True):
    return mk([(d, m, "FAIL x" if bad == (d, m) else "OK " + m) for d, m in DAYS if (d, m) not in skip], py)

def main():
    mon = date(2026, 11, 30)
    assert week_window(mon)[:2] == (date(2026, 11, 23), date(2026, 11, 29)) and week_window(date(2026, 12, 1))[:2] == week_window(mon)[:2]
    r = check_week(parse_runs([week()]), mon)
    assert len(r["ok"]) == 10 and not r["failed"] and not r["missing"], r
    assert "all 10 scheduled runs ran cleanly" in health_text(r)
    assert len(check_week(parse_runs([week(py=False)]), mon)["ok"]) == 10                       # shell-wrapper header format too
    r = check_week(parse_runs([week(skip={("2026-11-26", "lineups")})]), mon)
    assert r["missing"] == ["lineups Thu"] and "STOPPED/never ran: lineups Thu" in health_text(r) and "9/10" in health_text(r)
    r = check_week(parse_runs([week(bad=("2026-11-29", "sunday"))]), mon)
    assert r["failed"] and r["failed"][0].startswith("sunday Sun (FAIL x")
    assert "waivers Tue (no result)" in check_week(parse_runs([mk([("2026-11-24", "waivers", None)], True)]), mon)["failed"]
    assert len(check_week(parse_runs([week()]), mon, first_day=date(2026, 11, 26))["ok"]) == 6
    assert health_text(check_week({}, mon, first_day=date(2026, 12, 1))) == ""
    assert schedule(None) == [(m, d) for m, d in schedule(DEFAULT_SCHEDULE)] and len(schedule()) == 4
    custom = schedule([{"mode": "claims", "days": ["Mon", "Fri"]}, {"bad": 1}, {"mode": "x", "days": []}])
    assert custom == [("claims", {0, 4})], custom
    assert len(check_week(parse_runs([week()]), mon, custom)["ok"]) == 2
    print("test_health OK")

if __name__ == "__main__":
    main()
