"""Offline tests for the playoff picture (no network, no cookies). Run: python -m tests.test_playoff"""
from ff_companion.playoff import standings, remaining_games, playoff_picture, playoff_text

def T(i, w, l, pf, t=0): return {"id": i, "record": {"overall": {"wins": w, "losses": l, "ties": t, "pointsFor": pf}}}
def G(wk, h, a, win="UNDECIDED", tier="NONE"):
    return {"matchupPeriodId": wk, "home": {"teamId": h}, "away": {"teamId": a}, "winner": win, "playoffTierType": tier}

def main():
    teams = [T(1, 8, 2, 900), T(2, 8, 2, 950), T(3, 6, 4, 800), T(4, 5, 5, 700), T(5, 5, 5, 750), T(6, 1, 9, 500)]
    assert [i for i, _ in standings(teams)] == [2, 1, 3, 5, 4, 6]          # tie broken by points for
    sched = [G(9, 1, 2, "HOME"), G(11, 4, 5), G(11, 1, 6), G(11, 2, 3), G(12, 4, 1), G(12, 2, 6), G(12, 3, 5),
             G(13, 1, 3, tier="WINNERS_BRACKET"), G(14, 1, 2), {"matchupPeriodId": 12, "home": {"teamId": 3}, "winner": "UNDECIDED"}]
    rem = remaining_games(sched, 13)
    assert rem[4] == [5, 1] and rem[1] == [6, 4] and 3 in rem and rem[3] == [2, 5], rem   # decided/playoff/bye/post-reg skipped
    p = playoff_picture(teams, sched, 4, 4, 13)
    assert p["rank"] == 5 and p["record"] == "5-5" and p["left"] == 2 and p["status"] == "in the hunt"
    assert p["gb_leader"] == 3.0 and p["line"] == 0.0 and p["line_kind"] == "behind last playoff spot", p
    assert [o["rank"] for o in p["opps"]] == [4, 2]
    assert p["sos_rank"] is not None and 0 < p["sos"] < 1
    t = playoff_text(p)
    assert t.startswith("seed #5 of 6 (5-5), top 4 make playoffs") and "3 GB of 1st" in t and "2 reg-season game(s) left" in t, t
    # leader, no games left
    p1 = playoff_picture(teams, [], 2, 4, 13); t1 = playoff_text(p1)
    assert p1["rank"] == 1 and "leading the league" in t1 and "no regular-season games left" in t1 and p1["line_kind"].startswith("ahead"), t1
    # clinch / eliminate: 6 teams, top 4 -> team 6 (1-9) with 1 left is out; leader 8-2 vs three teams max below? 
    assert playoff_picture(teams, [G(11, 6, 5)], 6, 4, 13)["status"] == "eliminated"
    big = [T(1, 9, 1, 1), T(2, 1, 9, 1), T(3, 1, 9, 1), T(4, 1, 9, 1)]
    assert playoff_picture(big, [], 1, 1, 13)["status"] == "clinched a playoff spot"
    # degenerate input never raises
    assert playoff_picture(teams, None, 99, 4, 13) is None and playoff_picture([], [], 1, 4, 13) is None and playoff_text(None) == ""
    print("test_playoff OK")

if __name__ == "__main__":
    main()
