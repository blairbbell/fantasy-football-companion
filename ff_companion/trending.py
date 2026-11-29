"""trending - flag free agents whose ESPN ownership rose the most this week.
READ-ONLY: one extra kona_player_info GET per team; never adds, drops or claims. Suggestion info only."""
from .config import CFG
from .espn_common import BENCH, get, league_url, player_row

MIN_CHANGE = float(CFG.get("trending", {}).get("min_change", 1.0))
TOP_N = int(CFG.get("trending", {}).get("top_n", 5))

def parse_trending(pes, min_change=MIN_CHANGE, top_n=TOP_N, no_start=()):
    """Rank player-pool entries by weekly ownership change (percentage points). Entries with no ownership data,
    a change below min_change, or an injury tag in no_start (OUT/IR/suspended) are skipped."""
    rows = []
    for pe in pes or []:
        try:
            r = player_row(pe, BENCH)
        except Exception:
            continue
        o = (r["raw"].get("ownership") or {})
        chg, own = o.get("percentChange"), o.get("percentOwned")
        if chg is None or own is None or chg < min_change or r["inj"] in no_start:
            continue
        rows.append({"id": r["id"], "name": r["name"], "pos": r["pos"], "inj": r["inj"], "status": pe.get("status"),
                     "chg": round(float(chg), 1), "own": round(float(own), 1)})
    rows.sort(key=lambda x: (-x["chg"], -x["own"], x["name"]))
    return rows[:top_n]

def fetch_trending(s, lid, week, slot_ids, no_start=()):
    """Free agents / waiver players sorted by ESPN's weekly ownership change (GET only)."""
    flt = {"players": {"filterStatus": {"value": ["FREEAGENT", "WAIVERS"]}, "filterSlotIds": {"value": slot_ids}, "limit": 40,
                       "sortPercChanged": {"sortPriority": 1, "sortAsc": False}}}
    j = get(s, league_url(lid), params=[("view", "kona_player_info"), ("scoringPeriodId", str(week))], filt=flt)
    return parse_trending(j.get("players", []), no_start=no_start)

def trending_text(rows):
    """One-line text for the report/push, or '' when nothing is trending."""
    if not rows: return ""
    out = []
    for r in rows:
        tag = "waivers" if r.get("status") == "WAIVERS" else "FA"
        inj = "" if r["inj"] == "ACTIVE" else ", " + r["inj"].replace("INJURY_RESERVE", "IR").lower()
        out.append(f"{r['name']} ({r['pos']}, {tag}{inj}) +{r['chg']:g} pts to {r['own']:g}% owned")
    return "; ".join(out)
