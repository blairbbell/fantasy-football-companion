"""recap.py - Tuesday "Matchup recap" push: score, win/loss, top scorer and points left on the bench, one push per league.
READ-ONLY: one ESPN GET per league (mMatchupScore, then mBoxscore + mSettings for that week); never writes anything to ESPN.
Recaps the most recent DECIDED matchup of your team (so on Tuesday that is the week that just finished). Each
(league, week) is pushed at most once (state in reports/recap_state.json). Quiet hours, if you want them, are up to your notify hook.
Disable with "recap": {"enabled": false} in config.json.
Usage: python -m ff_companion.recap [--no-push] [--week N]     (--no-push: print only, no push, no state write)"""
import json, sys
from datetime import datetime
from .config import CFG
from .espn_common import (BENCH, IR, POSNAME, LOGDIR, REPORTS, session, get, league_url, load_leagues, optimize, notify, log_to,
                          ensure_dirs)

ENABLED = bool((CFG.get("recap") or {}).get("enabled", True))

STATE = REPORTS / "recap_state.json"
LOG = LOGDIR / f"recap_{datetime.now():%Y%m%d}.log"

def log(m): log_to(LOG, m)

def pick_matchup(schedule, my_id, week=None):
    """The game to recap: `week` if given and decided, else my latest decided game. Returns (game, 'home'|'away') or (None, None).
    Byes (no opponent) and undecided games are skipped."""
    best = None
    for g in schedule or []:
        h, a = g.get("home") or {}, g.get("away") or {}
        if my_id not in (h.get("teamId"), a.get("teamId")) or h.get("teamId") == a.get("teamId") or "teamId" not in a or "teamId" not in h:
            continue
        if g.get("winner") in (None, "UNDECIDED"): continue
        wk = g.get("matchupPeriodId") or 0
        if week is not None and wk != week: continue
        if best is None or wk > (best[0].get("matchupPeriodId") or 0): best = (g, "home" if h.get("teamId") == my_id else "away")
    return best if best else (None, None)

def _players(side):
    out = []
    for e in ((side.get("rosterForCurrentScoringPeriod") or {}).get("entries")) or []:
        pe = e.get("playerPoolEntry") or {}; p = pe.get("player") or {}
        out.append({"id": e.get("playerId") or p.get("id"), "name": p.get("fullName") or "?", "pos": POSNAME.get(p.get("defaultPositionId"), "?"),
                    "elig": p.get("eligibleSlots") or [], "slot": e.get("lineupSlotId"), "pts": float(pe.get("appliedStatTotal") or 0.0)})
    return out

def build_recap(game, side, slot_counts):
    """Facts for one matchup. slot_counts: {slotId(str|int): n}. Never raises on a missing optimal lineup."""
    me, opp = game[side], game["away" if side == "home" else "home"]
    mine, theirs = float(me.get("totalPoints") or 0.0), float(opp.get("totalPoints") or 0.0)
    w = game.get("winner")
    if w == "TIE" or (w not in ("HOME", "AWAY") and abs(mine - theirs) < 1e-9): res = "T"
    elif w in ("HOME", "AWAY"): res = "W" if w.lower() == side else "L"
    else: res = "W" if mine > theirs else "L"
    ps = _players(me)
    starters = [p for p in ps if p["slot"] not in (BENCH, IR)]
    bench = [p for p in ps if p["slot"] == BENCH]
    top = max(starters, key=lambda p: p["pts"]) if starters else None
    bench_pts = round(sum(p["pts"] for p in bench), 2)
    best_bench = max(bench, key=lambda p: p["pts"]) if bench else None
    optimal = None
    try:
        pool = [p for p in ps if p["slot"] != IR]
        if pool:
            desired, tot = optimize(pool, {int(k): v for k, v in slot_counts.items()}, {p["id"]: p["pts"] for p in pool})
            optimal = round(tot, 2)
    except Exception:
        optimal = None
    started = round(sum(p["pts"] for p in starters), 2)
    return {"week": game.get("matchupPeriodId"), "result": res, "mine": round(mine, 2), "opp": round(theirs, 2), "margin": round(mine - theirs, 2),
            "top": top, "bench_pts": bench_pts, "best_bench": best_bench, "optimal": optimal,
            "missed": (round(optimal - started, 2) if optimal is not None else None)}

def recap_text(r):
    if not r: return ""
    word = {"W": "WIN", "L": "LOSS", "T": "TIE"}[r["result"]]
    s = f"Wk{r['week']} {word} {r['mine']:.1f}-{r['opp']:.1f}" + (f" ({r['margin']:+.1f})" if r["result"] != "T" else "")
    if r["top"]: s += f". Top scorer: {r['top']['name']} ({r['top']['pos']}) {r['top']['pts']:.1f}"
    s += f". Bench: {r['bench_pts']:.1f} pts"
    bb = r["best_bench"]
    if bb and bb["pts"] > 0: s += f" (best {bb['name']} {bb['pts']:.1f})"
    if r["missed"] is not None:
        s += f". Optimal lineup +{r['missed']:.1f}" + (" (would have flipped the result)" if (r["result"] == "L" and r["margin"] + r["missed"] > 0) else "") if r["missed"] > 0.05 else ". Lineup was optimal"
    return s + "."

def _state():
    try: return json.loads(STATE.read_text())
    except Exception: return {}

def run(push=True, week=None):
    if not ENABLED: log("recap disabled in config"); return 0
    ensure_dirs()
    leagues = load_leagues(); cfg = leagues.get("leagues") or []
    s = session(); st = _state(); rc = 0
    for L in cfg:
        lid, tid = L["leagueId"], L["teamId"]
        try:
            j = get(s, league_url(lid), params=[("view", "mMatchupScore")])
            game, side = pick_matchup(j.get("schedule"), tid, week)
            if not game: log(f"{L['league']}: no decided matchup to recap"); continue
            wk = game["matchupPeriodId"]
            if push and st.get(str(lid)) == wk: log(f"{L['league']}: wk{wk} already recapped"); continue
            # box score rosters are only historical when scoringPeriodId names that week (football: matchup period == scoring period)
            j = get(s, league_url(lid), params=[("view", "mMatchupScore"), ("view", "mBoxscore"), ("view", "mSettings"), ("scoringPeriodId", str(wk)), ("matchupPeriodId", str(wk))])
            game, side = pick_matchup(j.get("schedule"), tid, wk)
            if not game: log(f"{L['league']}: wk{wk} box score unavailable"); rc = 1; continue
            txt = recap_text(build_recap(game, side, ((j.get("settings") or {}).get("rosterSettings") or {}).get("lineupSlotCounts") or L.get("slots") or {}))
            log(f"{L['league']}: {txt}")
            if push:
                res = notify(f"Fantasy recap: {L['league']}", txt)
                if "failed" not in res:
                    if res != "disabled":   # nothing was sent when notifications are off: do not mark it done
                        st[str(lid)] = wk
                        STATE.write_text(json.dumps(st))
                else: rc = 1
        except Exception as e:
            if isinstance(e, SystemExit): raise
            log(f"{L.get('league', lid)}: recap failed: {type(e).__name__} {str(e)[:80]}"); rc = 1
    return rc

if __name__ == "__main__":
    a = sys.argv[1:]
    wk = int(a[a.index("--week") + 1]) if "--week" in a else None
    sys.exit(run(push="--no-push" not in a, week=wk))
