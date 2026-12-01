"""playoff.py - "Playoff picture" for the Tuesday waivers report: standings, games back, remaining-schedule strength.
READ-ONLY: one ESPN GET per league (mTeam + mMatchupScore + mSettings + mStatus); never writes anything.
Disable with "playoff": {"enabled": false} in config.json. Standings are computed from records (wins, then points for) rather than ESPN's playoffSeed, which can lag."""
from .config import CFG
from .espn_common import get, league_url

ENABLED = bool(CFG.get("playoff", {}).get("enabled", True))


def _rec(t):
    o = (t.get("record") or {}).get("overall") or {}
    return {"w": o.get("wins") or 0, "l": o.get("losses") or 0, "t": o.get("ties") or 0, "pf": o.get("pointsFor") or 0.0}

def _pct(r):
    g = r["w"] + r["l"] + r["t"]
    return (r["w"] + 0.5 * r["t"]) / g if g else 0.0

def _wins(r):   # tie counts half a win
    return r["w"] + 0.5 * r["t"]

def standings(teams):
    """[(team_id, rec)] best first: win pct, then points for."""
    rows = [(t["id"], _rec(t)) for t in teams]
    rows.sort(key=lambda x: (-_pct(x[1]), -x[1]["pf"]))
    return rows

def remaining_games(schedule, reg_weeks):
    """{team_id: [opponent_id, ...]} for undecided regular-season matchups, in week order."""
    out = {}
    for g in sorted(schedule or [], key=lambda g: g.get("matchupPeriodId") or 0):
        if g.get("winner") != "UNDECIDED" or (g.get("matchupPeriodId") or 0) > reg_weeks: continue
        if g.get("playoffTierType") not in (None, "NONE"): continue
        h, a = (g.get("home") or {}).get("teamId"), (g.get("away") or {}).get("teamId")
        if h is None or a is None: continue   # bye week
        out.setdefault(h, []).append(a); out.setdefault(a, []).append(h)
    return out

def playoff_picture(teams, schedule, my_id, playoff_teams, reg_weeks):
    st = standings(teams)
    ids = [i for i, _ in st]
    if my_id not in ids or playoff_teams < 1: return None
    rec = dict(st); n = len(st)
    rank = {i: k + 1 for k, i in enumerate(ids)}
    rem = remaining_games(schedule, reg_weeks)
    me = rec[my_id]
    cut = min(playoff_teams, n)
    leader = rec[ids[0]]
    gb = lambda a, b: ((a["w"] - b["w"]) + (b["l"] - a["l"])) / 2.0   # games ahead of b (negative = behind)
    gb_leader = max(0.0, gb(leader, me))
    # vs the playoff line: if in, cushion over the first team out; if out, games behind the last team in
    if rank[my_id] <= cut:
        ref = rec[ids[cut]] if cut < n else None
        line = round(gb(me, ref), 1) if ref else None; line_kind = "ahead of first team out"
    else:
        line = round(gb(rec[ids[cut - 1]], me), 1); line_kind = "behind last playoff spot"
    left = len(rem.get(my_id, []))
    max_w = {i: _wins(rec[i]) + len(rem.get(i, [])) for i in ids}
    status = "in the hunt"
    if sum(1 for i in ids if i != my_id and max_w[i] < _wins(me)) >= n - cut: status = "clinched a playoff spot"
    elif sum(1 for i in ids if i != my_id and _wins(rec[i]) > max_w[my_id]) >= cut: status = "eliminated"
    opps = rem.get(my_id, [])
    sos = round(sum(_pct(rec[o]) for o in opps) / len(opps), 3) if opps else None
    # strength rank among all teams: 1 = toughest remaining schedule
    allsos = {i: (sum(_pct(rec[o]) for o in rem[i]) / len(rem[i])) for i in ids if rem.get(i)}
    sos_rank = (sorted(allsos, key=lambda i: -allsos[i]).index(my_id) + 1) if my_id in allsos else None
    return {"rank": rank[my_id], "teams": n, "cut": cut, "record": f"{me['w']}-{me['l']}" + (f"-{me['t']}" if me["t"] else ""),
            "gb_leader": gb_leader, "line": line, "line_kind": line_kind, "left": left, "status": status,
            "sos": sos, "sos_rank": sos_rank, "sos_of": len(allsos),
            "opps": [{"rank": rank[o], "rec": f"{rec[o]['w']}-{rec[o]['l']}" + (f"-{rec[o]['t']}" if rec[o]["t"] else "")} for o in opps]}

def playoff_text(p):
    if not p: return ""
    s = f"seed #{p['rank']} of {p['teams']} ({p['record']}), top {p['cut']} make playoffs - {p['status']}"
    s += f"; {p['gb_leader']:g} GB of 1st" if p["gb_leader"] else "; leading the league"
    if p["line"] is not None: s += f", {abs(p['line']):g} {p['line_kind']}"
    if p["left"]:
        s += f"; {p['left']} reg-season game(s) left"
        if p["sos"] is not None:
            s += f", opp win% {p['sos']:.3f} (#{p['sos_rank']} toughest of {p['sos_of']})"
        s += ": " + ", ".join(f"#{o['rank']} ({o['rec']})" for o in p["opps"])
    else:
        s += "; no regular-season games left"
    return s

def fetch_playoff(s, lid, my_id):
    if not ENABLED: return None
    j = get(s, league_url(lid), params=[("view", "mTeam"), ("view", "mMatchupScore"), ("view", "mSettings")])
    ss = j["settings"]["scheduleSettings"]
    return playoff_picture(j["teams"], j.get("schedule"), my_id, ss.get("playoffTeamCount") or 0, ss.get("matchupPeriodCount") or 0)
