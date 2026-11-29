"""No-network tests for the offseason gate, calendar season, and per-run ESPN fetch cache.
Run: python -m tests.test_offseason
"""
import json, os, tempfile
from datetime import datetime
from pathlib import Path
from ff_companion import espn_common as fc

fails = 0

def check(name, got, exp):
    global fails
    if got != exp:
        print(f"FAIL  {name}: got {got!r} expected {exp!r}")
        fails += 1
    else:
        print(f"PASS  {name}")

def main():
    # calendar season: NFL/ESPN year is the year the season starts (August onward)
    check("calendar Aug 2026 -> 2026", fc.calendar_season(datetime(2026, 8, 1)), 2026)
    check("calendar Nov 2026 -> 2026", fc.calendar_season(datetime(2026, 11, 29)), 2026)
    check("calendar Jan 2027 -> 2026 (still the 2026 season)", fc.calendar_season(datetime(2027, 1, 15)), 2026)
    check("calendar Feb 2027 -> 2026", fc.calendar_season(datetime(2027, 2, 28)), 2026)
    check("calendar Jul 2027 -> 2026", fc.calendar_season(datetime(2027, 7, 31)), 2026)
    check("calendar Aug 2027 -> 2027", fc.calendar_season(datetime(2027, 8, 1)), 2027)
    check("SEASON is derived, not a leftover hardcoded value check (equals calendar now)", fc.SEASON, fc.calendar_season())

    # in-season / playoffs must keep running
    check("midseason is not over", fc.season_is_over({"latestScoringPeriod": 13, "finalScoringPeriod": 18, "isExpired": False}), False)
    check("final/playoff week is not over (do not cut off playoffs)", fc.season_is_over({"latestScoringPeriod": 18, "finalScoringPeriod": 18, "isExpired": False}), False)
    check("week before final is not over", fc.season_is_over({"latestScoringPeriod": 17, "finalScoringPeriod": 18}), False)

    # season over
    check("latest past final is over", fc.season_is_over({"latestScoringPeriod": 19, "finalScoringPeriod": 18, "isExpired": False}), True)
    check("isExpired is over even on the final week", fc.season_is_over({"latestScoringPeriod": 18, "finalScoringPeriod": 18, "isExpired": True}), True)
    check("isExpired alone is over", fc.season_is_over({"isExpired": True}), True)

    # fail open
    check("empty status is not over", fc.season_is_over({}), False)
    check("None is not over", fc.season_is_over(None), False)
    check("malformed periods are not over", fc.season_is_over({"latestScoringPeriod": "x", "finalScoringPeriod": 18}), False)
    check("isActive False alone is not over (do not skip midseason on that flag)", fc.season_is_over({"latestScoringPeriod": 13, "finalScoringPeriod": 18, "isActive": False}), False)

    # per-run cache: pro_schedule + team_roster share one file; refresh bypasses roster cache
    with tempfile.TemporaryDirectory() as td:
        cache = Path(td) / "cache.json"
        os.environ[fc.CACHE_ENV] = str(cache)
        try:
            class SchedSess:
                def __init__(self):
                    self.gets = 0
                def get(self, url, params=None, headers=None, timeout=60):
                    self.gets += 1
                    class R:
                        status_code = 200
                        def raise_for_status(self): pass
                        def json(self):
                            return {"settings": {"proTeams": [
                                {"id": 1, "abbrev": "DET", "byeWeek": 5, "proGamesByScoringPeriod": {"13": [{"date": 1}]}}
                            ]}}
                    return R()
            s = SchedSess()
            a = fc.pro_schedule(s)
            b = fc.pro_schedule(s)
            check("pro_schedule hits the network once when cached", s.gets, 1)
            check("cached schedule keeps int team keys", 1 in b, True)
            check("cached schedule keeps int week keys", 13 in b[1]["games"], True)
            check("week_started works on a cached schedule", fc.week_started(b, 13, now_ms=2), True)
            check("cache file exists (single file, overwritten)", cache.exists(), True)

            class RosterSess:
                def __init__(self):
                    self.gets = 0
                def get(self, url, params=None, headers=None, timeout=60):
                    self.gets += 1
                    class R:
                        status_code = 200
                        def raise_for_status(self): pass
                        def json(self):
                            return {"teams": [{"id": 7, "roster": {"entries": [
                                {"lineupSlotId": 0, "playerPoolEntry": {"player": {
                                    "id": 11, "fullName": "A", "defaultPositionId": 1, "eligibleSlots": [0, 20],
                                    "proTeamId": 1, "injuryStatus": "ACTIVE"
                                }}}
                            ]}}]}
                    return R()
            rs = RosterSess()
            j1, p1 = fc.team_roster(rs, 100, 7, 13)
            j2, p2 = fc.team_roster(rs, 100, 7, 13)
            check("team_roster hits the network once when cached", rs.gets, 1)
            check("cached roster player id", p2[0]["id"], 11)
            fc.team_roster(rs, 100, 7, 13, refresh=True)
            check("refresh=True bypasses the roster cache (needed after a lineup POST)", rs.gets, 2)
            fc.cache_invalidate_rosters()
            fc.team_roster(rs, 100, 7, 13)
            check("invalidate_rosters forces a refetch", rs.gets, 3)
            # mStatus-only league() shares the cache
            class StatusSess:
                def __init__(self):
                    self.gets = 0
                def get(self, url, params=None, headers=None, timeout=60):
                    self.gets += 1
                    class R:
                        status_code = 200
                        def raise_for_status(self): pass
                        def json(self):
                            return {"status": {"latestScoringPeriod": 13, "finalScoringPeriod": 18, "isExpired": False}}
                    return R()
            ss = StatusSess()
            st1 = fc.league(ss, 100, ["mStatus"])
            st2 = fc.league(ss, 100, ["mStatus"])
            check("mStatus is fetched once per run", ss.gets, 1)
            check("mStatus latest week", st2["status"]["latestScoringPeriod"], 13)
        finally:
            os.environ.pop(fc.CACHE_ENV, None)


    # save_state prune: `if cur_week` used to skip the prune when called as save_state(st, None)
    # and would also skip week 0; the fix uses `is not None` and main() passes the current week.
    from ff_companion import autofill as af
    with tempfile.TemporaryDirectory() as td:
        af.REPORTS = Path(td)
        af.STATE = Path(td) / "autofill_state.json"
        st = {"moves": {"1|10": 1, "1|11": 1, "1|13": 2}, "pending": []}
        af.save_state(st, None)
        kept = json.loads(af.STATE.read_text())["moves"]
        check("save_state(st, None) does not prune (week unknown)", kept, {"1|10": 1, "1|11": 1, "1|13": 2})
        af.save_state(st, 13)
        kept = json.loads(af.STATE.read_text())["moves"]
        check("save_state(st, 13) drops weeks older than current-2", kept, {"1|11": 1, "1|13": 2})

    print("OFFSEASON/CACHE TEST:", "ALL PASS" if fails == 0 else "FAILED")
    return fails

def test_offseason():  # pytest entry point
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
