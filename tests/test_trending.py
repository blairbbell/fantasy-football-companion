"""Offline tests for the trending-pickups ranking (no network, no cookies)."""
from ff_companion.trending import parse_trending, trending_text

def pe(i, name, chg, own, inj="ACTIVE", status="FREEAGENT"):
    return {"status": status, "player": {"id": i, "fullName": name, "defaultPositionId": 2, "proTeamId": 1,
            "injuryStatus": inj, "ownership": {"percentChange": chg, "percentOwned": own}}}

def main():
    pool = [pe(1, "A", 2.5, 40), pe(2, "B", 9.0, 12.34, status="WAIVERS"), pe(3, "C", 0.2, 80), pe(4, "D", -3, 60),
            pe(5, "E", 20, 50, inj="OUT"), pe(6, "F", None, 10), pe(7, "G", 2.5, 55)]
    rows = parse_trending(pool, no_start=("OUT", "INJURY_RESERVE"))
    assert [r["name"] for r in rows] == ["B", "G", "A"], rows           # sorted by change, ties by ownership; C/D/E/F skipped
    assert parse_trending(pool, top_n=1)[0]["name"] == "E"
    assert parse_trending([], ) == [] and parse_trending(None) == []
    assert trending_text([]) == ""
    t = trending_text(rows)
    assert t.startswith("B (RB, waivers) +9 pts to 12.3% owned"), t
    assert "G (RB, FA) +2.5 pts to 55% owned" in t, t
    print("test_trending OK")

if __name__ == "__main__":
    main()
