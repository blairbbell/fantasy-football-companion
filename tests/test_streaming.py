"""Offline tests for the streaming D/ST suggestion (no network, no cookies)."""
from ff_companion import streaming as S
from ff_companion.streaming import parse_opponents, allowed_by_opponent, opp_adjust, dst_row, suggest_stream, stream_text

SEASON = S.SEASON
def stat(src, split, wk, total):
    return {"statSourceId": src, "statSplitTypeId": split, "scoringPeriodId": wk, "seasonId": SEASON, "appliedTotal": total}

def pe(i, name, team, proj, status="FREEAGENT", inj="ACTIVE", wk=10, own=10, hist=()):
    stats = [stat(1, 1, wk, proj)] if proj is not None else []
    stats += [stat(0, 1, w, t) for w, t in hist]
    return {"status": status, "player": {"id": i, "fullName": name, "defaultPositionId": 16, "proTeamId": team,
            "injuryStatus": inj, "ownership": {"percentOwned": own}, "stats": stats}}

def main():
    # teams 1..4; week 10: 1 hosts 2, 3 hosts 4; team 4 is on bye in week 11
    sched = [{"id": 1, "proGamesByScoringPeriod": {"10": [{"homeProTeamId": 1, "awayProTeamId": 2}]}},
             {"id": 3, "proGamesByScoringPeriod": {"10": [{"homeProTeamId": 3, "awayProTeamId": 4}], "11": [{"homeProTeamId": 3, "awayProTeamId": 1}]}}]
    opps = parse_opponents(sched)
    assert opps[1][10] == (2, True) and opps[2][10] == (1, False) and opps[4][10] == (3, False) and 11 not in opps[4]
    # opponent factor: D/STs scored 12,10,14 against team 2's offense (weak) and 2,4,0 against team 3's (strong)
    rows = [pe(1, "D1", 1, 5, hist=[(7, 12), (8, 10), (9, 14)])]
    opps2 = {1: {7: (2, True), 8: (2, True), 9: (2, True)}, 5: {7: (3, True), 8: (3, True), 9: (3, True)}}
    rows.append(pe(5, "D5", 5, 5, hist=[(7, 2), (8, 4), (9, 0)]))
    allowed, lg = allowed_by_opponent(rows, opps2, 9)
    assert allowed == {2: 12.0, 3: 2.0} and lg == 7.0, (allowed, lg)
    assert opp_adjust(2, allowed, lg) == 2.0 and opp_adjust(3, allowed, lg) == -2.0 and opp_adjust(9, allowed, lg) == 0.0   # capped / unknown
    assert allowed_by_opponent(rows, opps2, 9, lookback=1)[0] == {}                                                       # <3 samples dropped
    assert allowed_by_opponent(None, opps2, 9) == ({}, 0.0)
    # ranking
    opps = {1: {10: (2, True)}, 2: {10: (1, False)}, 3: {10: (4, True)}, 4: {10: (3, False)}, 5: {10: (1, True)}}
    allowed, lg = {1: 9.0, 4: 5.0, 3: 5.0}, 7.0
    abbrev = {1: "AAA", 2: "BBB", 3: "CCC", 4: "DDD"}
    pool = [pe(10, "Fa1", 2, 6.0), pe(11, "Fa2", 3, 7.0), pe(12, "Bye", 9, 9.0), pe(13, "Out", 4, 11.0, inj="OUT"),
            pe(14, "Owned", 5, 12.0, status="ONTEAM"), pe(15, "NoProj", 1, None), pe(16, "Wv", 4, 5.5, status="WAIVERS")]
    # Fa1 faces team 1: allowed 9 vs avg 7 -> +1.0 => 7.0; Fa2 faces 4: 5 -> -1.0 => 6.0; Wv faces 3: -1.0 => 4.5
    mine = [{"raw": pe(20, "Mine", 3, 3.0)["player"]}]
    r = suggest_stream(pool, mine, 10, opps, allowed, lg, abbrev)
    assert r["pick"]["name"] == "Fa1" and r["pick"]["score"] == 7.0 and r["pick"]["opp"] == "AAA" and r["pick"]["home"] is False, r
    assert [a["name"] for a in r["alts"]] == ["Fa2"] or [a["name"] for a in r["alts"]][0] == "Fa2"
    assert "Bye" not in [r["pick"]["name"]] + [a["name"] for a in r["alts"]] and all(a["name"] not in ("Out", "Owned", "NoProj") for a in r["alts"])
    assert r["current"]["name"] == "Mine"
    # not enough gain over my own D/ST -> no suggestion
    assert suggest_stream(pool, [{"raw": pe(21, "Good", 3, 7.5)["player"]}], 10, opps, allowed, lg, abbrev) is None
    # my D/ST on bye -> suggest the best
    assert suggest_stream(pool, [{"raw": pe(22, "ByeMine", 9, 8.0)["player"]}], 10, opps, allowed, lg, abbrev)["pick"]["name"] == "Fa1"
    # no D/ST on roster at all, and empty pool
    assert suggest_stream(pool, [], 10, opps, allowed, lg, abbrev)["current"] is None
    assert suggest_stream([], mine, 10, opps, allowed, lg) is None and suggest_stream(None, None, 10, opps, allowed, lg) is None
    # text
    t = stream_text(r)
    assert t.startswith("Fa1 (FA) @ AAA proj 6 +1 opp (your Mine"), t
    assert "also: Fa2 (FA) @ DDD proj 7 -1 opp" in t or "also: Fa2 (FA) vs DDD proj 7 -1 opp" in t, t
    assert stream_text(None) == ""
    print("test_streaming OK")

if __name__ == "__main__":
    main()
