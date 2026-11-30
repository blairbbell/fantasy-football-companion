"""streaming - Tuesday streaming D/ST suggestion: best free-agent defense for next week.
READ-ONLY: three GETs (schedule once per run, plus two player-pool GETs per team); never adds, drops or claims.
Ranks free-agent D/STs by ESPN's projection for the week plus a small opponent factor (how many fantasy points
D/STs have scored against that opponent recently), and only suggests when it beats your best D/ST by min_gain.
Tune with "streaming" in config.json."""
from .config import CFG
from .espn_common import SEASON, READS, get, league_url

_C = CFG.get("streaming", {})
MIN_GAIN = float(_C.get("min_gain", 1.0))      # required score edge over your best rostered D/ST
OPP_WEIGHT = float(_C.get("opp_weight", 0.5))  # share of the opponent's soft/tough D/ST points-allowed delta added
OPP_CAP = float(_C.get("opp_cap", 2.0))        # max opponent adjustment either way
LOOKBACK = int(_C.get("lookback", 6))          # played weeks used for the opponent factor
ALTS = int(_C.get("alternates", 2))            # runner-up streamers listed

NO_DST_OK = ("OUT", "INJURY_RESERVE", "SUSPENSION", "INACTIVE")
DST_SLOT = 16
_OPP_CACHE = {}

def parse_opponents(proteams):
    """{proTeamId: {week: (opponentProTeamId, is_home)}} from ESPN's proTeamSchedules proTeams list."""
    out = {}
    for t in proteams or []:
        for w, games in (t.get("proGamesByScoringPeriod") or {}).items():
            for g in games:
                h, a = g.get("homeProTeamId"), g.get("awayProTeamId")
                if h is None or a is None:
                    continue
                out.setdefault(h, {})[int(w)] = (a, True)
                out.setdefault(a, {})[int(w)] = (h, False)
    return out

def fetch_opponents(s):
    """One GET per run (memoised). Failure raises; the caller turns it into a note."""
    if "opp" not in _OPP_CACHE:
        j = get(s, READS, params={"view": "proTeamSchedules_wl"})
        _OPP_CACHE["opp"] = parse_opponents(j["settings"]["proTeams"])
    return _OPP_CACHE["opp"]

def dst_pool_filter(week):
    return {"players": {"filterSlotIds": {"value": [DST_SLOT]}, "limit": 40,
                        "filterStatsForTopScoringPeriodIds": {"value": 2, "additionalValue": [f"00{SEASON}", f"10{SEASON}", f"11{SEASON}{week}"]},
                        "sortPercOwned": {"sortPriority": 1, "sortAsc": False}}}

def history_filter(week):
    """Same pool, but with per-week actual stats for the weeks played this season (used for the opponent factor)."""
    f = dst_pool_filter(week)
    f["players"]["filterStatsForTopScoringPeriodIds"] = {"value": 18, "additionalValue": [f"00{SEASON}"]}
    return f

def allowed_by_opponent(hist_pes, opps, latest_week, lookback=LOOKBACK):
    """Average D/ST fantasy points scored AGAINST each offense over its last `lookback` played weeks.
    Returns ({opponentProTeamId: avg}, league_avg). Opponents with fewer than 3 samples are left out."""
    samples = {}
    for pe in hist_pes or []:
        p = pe.get("player") or {}
        team = p.get("proTeamId")
        for st in p.get("stats") or []:
            if st.get("statSourceId") != 0 or st.get("statSplitTypeId") != 1 or st.get("seasonId") != SEASON:
                continue
            w = st.get("scoringPeriodId")
            if not isinstance(w, int) or w < 1 or w > latest_week or w < latest_week - lookback + 1:
                continue
            o = (opps.get(team) or {}).get(w)
            if o is None or st.get("appliedTotal") is None:
                continue
            samples.setdefault(o[0], []).append(float(st["appliedTotal"]))
    avg = {k: sum(v) / len(v) for k, v in samples.items() if len(v) >= 3}
    lg = sum(avg.values()) / len(avg) if avg else 0.0
    return avg, lg

def opp_adjust(opp_id, allowed, lg, weight=OPP_WEIGHT, cap=OPP_CAP):
    """Points added for a soft opponent (it gives D/STs more than average) or removed for a tough one."""
    if opp_id not in allowed:
        return 0.0
    return round(max(-cap, min(cap, weight * (allowed[opp_id] - lg))), 2)

def dst_row(pe, week, opps, allowed, lg, abbrev=None):
    """One scored D/ST entry, or None when he has no game that week / unusable."""
    p = pe.get("player") or {}
    team = p.get("proTeamId")
    o = (opps.get(team) or {}).get(week)
    if o is None:
        return None            # bye / no game
    inj = p.get("injuryStatus") or "ACTIVE"
    proj = None
    for st in p.get("stats") or []:
        if st.get("statSourceId") == 1 and st.get("statSplitTypeId") == 1 and st.get("scoringPeriodId") == week and st.get("seasonId") == SEASON:
            proj = st.get("appliedTotal")
    if proj is None or proj <= 0:
        return None
    adj = opp_adjust(o[0], allowed, lg)
    return {"id": p.get("id"), "name": p.get("fullName"), "inj": inj, "status": pe.get("status"), "proj": round(float(proj), 1),
            "adj": adj, "score": round(float(proj) + adj, 1), "opp": (abbrev or {}).get(o[0], str(o[0])), "home": o[1],
            "own": round(float((p.get("ownership") or {}).get("percentOwned") or 0), 1)}

def suggest_stream(pool_pes, roster_dsts, week, opps, allowed, lg, abbrev=None, min_gain=MIN_GAIN, alts=ALTS):
    """Best free-agent D/ST for `week` vs the best D/ST already on the roster.
    pool_pes: player-pool entries (all D/STs; status FREEAGENT/WAIVERS = available).
    roster_dsts: roster D/ST player rows (ff_common.player_row output, 'raw' has the ESPN player).
    Returns None when nothing beats the roster D/ST by min_gain, else {"pick","alts","current"}. Suggestion only."""
    cur = None
    for r in roster_dsts or []:
        row = dst_row({"player": r["raw"], "status": "ONTEAM"}, week, opps, allowed, lg, abbrev)
        if row and (cur is None or row["score"] > cur["score"]):
            cur = row
    cands = []
    for pe in pool_pes or []:
        if pe.get("status") not in ("FREEAGENT", "WAIVERS"):
            continue
        row = dst_row(pe, week, opps, allowed, lg, abbrev)
        if row and row["inj"] not in NO_DST_OK:
            cands.append(row)
    cands.sort(key=lambda x: (-x["score"], -x["own"], x["name"] or ""))
    if not cands:
        return None
    if cur is not None and cands[0]["score"] < cur["score"] + min_gain:
        return None
    return {"pick": cands[0], "alts": cands[1:1 + alts], "current": cur}

def fetch_dst_pool(s, lid, week):
    params = [("view", "kona_player_info"), ("scoringPeriodId", str(week))]
    return get(s, league_url(lid), params=params, filt=dst_pool_filter(week)).get("players", [])

def fetch_stream(s, lid, week, latest_week, roster):
    """Two GETs per league (current pool + history) plus one shared schedule GET. Read-only."""
    opps = fetch_opponents(s)
    pool = fetch_dst_pool(s, lid, week)
    try:
        hist = get(s, league_url(lid), params=[("view", "kona_player_info"), ("scoringPeriodId", str(week))], filt=history_filter(week)).get("players", [])
        allowed, lg = allowed_by_opponent(hist, opps, latest_week)
    except SystemExit:
        raise
    except Exception:
        allowed, lg = {}, 0.0       # opponent factor is optional: fall back to the projection alone
    dsts = [r for r in roster if r.get("posId") == DST_SLOT]
    return suggest_stream(pool, dsts, week, opps, allowed, lg, abbrev=_abbrev(s))

def _abbrev(s):
    if "abbrev" not in _OPP_CACHE:
        j = get(s, READS, params={"view": "proTeamSchedules_wl"})
        _OPP_CACHE["abbrev"] = {t["id"]: t["abbrev"] for t in j["settings"]["proTeams"]}
    return _OPP_CACHE["abbrev"]

def stream_text(r):
    """One-line text for report/push, or '' when there is no upgrade to suggest."""
    if not r:
        return ""
    def one(x):
        tag = "waivers" if x.get("status") == "WAIVERS" else "FA"
        inj = "" if x["inj"] == "ACTIVE" else ", " + x["inj"].lower()
        return f"{x['name']} ({tag}{inj}) {'vs' if x['home'] else '@'} {x['opp']} proj {x['proj']:g}" + (f" {x['adj']:+g} opp" if x["adj"] else "")
    t = one(r["pick"])
    if r.get("current"):
        c = r["current"]
        t += f" (your {c['name']} {'vs' if c['home'] else '@'} {c['opp']} rates {c['score']:g}; pick rates {r['pick']['score']:g})"
    if r.get("alts"):
        t += "; also: " + "; ".join(one(a) for a in r["alts"])
    return t
