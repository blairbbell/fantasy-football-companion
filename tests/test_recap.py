"""Offline tests for the matchup recap (no network, no cookies). Run: python -m tests.test_recap"""
from ff_companion.recap import pick_matchup, build_recap, recap_text

def P(pid, name, pos, elig, slot, pts):
    return {"playerId": pid, "lineupSlotId": slot, "playerPoolEntry": {"appliedStatTotal": pts, "player": {
        "id": pid, "fullName": name, "defaultPositionId": pos, "eligibleSlots": elig}}}
def G(wk, h, a, win, hp=0, ap=0, hroster=None):
    return {"matchupPeriodId": wk, "winner": win, "home": {"teamId": h, "totalPoints": hp, "rosterForCurrentScoringPeriod": {"entries": hroster or []}},
            "away": {"teamId": a, "totalPoints": ap}}
SLOTS = {"0": 1, "2": 1, "23": 1, "20": 3}
ROSTER = [P(1, "QB One", 1, [0, 20], 0, 20.0), P(2, "RB One", 2, [2, 23, 20], 2, 5.0), P(3, "RB Two", 2, [2, 23, 20], 23, 6.0),
          P(4, "RB Three", 2, [2, 23, 20], 20, 15.0), P(5, "WR One", 3, [23, 20], 20, 9.0), P(6, "Injured", 3, [23, 20], 21, 30.0)]

def main():
    sched = [G(1, 1, 2, "HOME"), G(2, 3, 1, "AWAY"), G(3, 1, 2, "UNDECIDED"), {"matchupPeriodId": 4, "winner": "HOME", "home": {"teamId": 1}}]
    g, side = pick_matchup(sched, 1); assert g["matchupPeriodId"] == 2 and side == "away"      # latest decided; bye/undecided skipped
    assert pick_matchup(sched, 1, week=1)[1] == "home" and pick_matchup(sched, 1, week=3) == (None, None) and pick_matchup(None, 1) == (None, None)
    assert pick_matchup(sched, 99) == (None, None)
    r = build_recap(G(5, 1, 2, "AWAY", 46.0, 50.0, ROSTER), "home", SLOTS)
    assert r["result"] == "L" and r["margin"] == -4.0 and r["top"]["name"] == "QB One" and r["top"]["pts"] == 20.0
    assert r["bench_pts"] == 24.0 and r["best_bench"]["name"] == "RB Three"                      # IR player excluded from bench
    assert r["optimal"] == 44 and r["missed"] == 13.0, r                                         # QB 20 + RB 15 + FLEX 9 vs started 31
    t = recap_text(r)
    assert t.startswith("Wk5 LOSS 46.0-50.0 (-4.0). Top scorer: QB One (QB) 20.0. Bench: 24.0 pts (best RB Three 15.0)"), t
    assert "would have flipped the result" in t, t
    w = recap_text(build_recap(G(6, 1, 2, "HOME", 60, 50.5, ROSTER[:3]), "home", SLOTS)); assert "WIN 60.0-50.5 (+9.5)" in w and "Lineup was optimal" in w, w
    tie = build_recap(G(7, 1, 2, "TIE", 50, 50, ROSTER[:1]), "home", SLOTS); assert tie["result"] == "T" and " (+" not in recap_text(tie)
    away = build_recap({"matchupPeriodId": 8, "winner": "AWAY", "home": {"teamId": 2, "totalPoints": 10}, "away": {"teamId": 1, "totalPoints": 20, "rosterForCurrentScoringPeriod": {"entries": []}}}, "away", SLOTS)
    assert away["result"] == "W" and away["top"] is None and away["optimal"] is None and recap_text(away).startswith("Wk8 WIN 20.0-10.0")
    assert build_recap(G(9, 1, 2, "HOME", 5, 3, [{"lineupSlotId": 0}]), "home", {"bad": 1}) is not None   # malformed input never raises
    assert recap_text(None) == ""
    # run(): mocked ESPN + notify; pushes once per (league, week), --no-push never notifies or writes state
    import tempfile, pathlib
    from ff_companion import recap as R
    sent = []
    full = G(5, 1, 2, "HOME", 60, 50, ROSTER); full["home"]["rosterForCurrentScoringPeriod"]["entries"] = ROSTER
    R.STATE = pathlib.Path(tempfile.mkdtemp()) / "recap_state.json"; R.LOG = R.STATE.parent / "r.log"
    R.ensure_dirs = lambda: None; R.session = lambda: None
    R.load_leagues = lambda: {"leagues": [{"leagueId": 11, "teamId": 1, "league": "League A"}]}
    R.get = lambda s, url, params=None, filt=None: {"schedule": [full], "settings": {"rosterSettings": {"lineupSlotCounts": SLOTS}}}
    R.notify = lambda title, msg: sent.append((title, msg)) or "ok"
    assert R.run(push=False) == 0 and sent == [] and not R.STATE.exists()
    assert R.run() == 0 and len(sent) == 1 and sent[0][1].startswith("Wk5 WIN 60.0-50.0") and R.run() == 0 and len(sent) == 1   # second run: already recapped
    R.notify = lambda title, msg: "command failed"; R.STATE.unlink()
    assert R.run() == 1 and not R.STATE.exists()                                                           # failed send: retry next run
    print("test_recap OK")

if __name__ == "__main__":
    main()
