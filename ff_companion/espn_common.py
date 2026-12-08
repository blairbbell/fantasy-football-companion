"""Shared ESPN fantasy football API helpers (requests + espn_s2/SWID cookies).

Auth uses the two cookies ESPN sets for a logged-in browser session: `espn_s2` and `SWID`.
They are read from environment variables (ESPN_S2 / ESPN_SWID) or from a git-ignored JSON file.
Values are never printed or logged.

Every ESPN write goes through post_lineup(), whose guard refuses anything that is not a pure
lineup-slot move (no adds/drops/waiver claims/trades/IR moves, no locked players, own team only).
"""
from __future__ import annotations
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

from .config import CFG
from .notify import notify  # noqa: F401  (re-exported for the CLI modules)

DATA = CFG["data_dir"]
LOGDIR = DATA / "logs"
REPORTS = DATA / "reports"
LEAGUES_PATH = DATA / "leagues.json"     # written by discover.py when config.json lists no leagues
SEASON = int(CFG["season"])
GAME = "ffl"
CACHE_ENV = "FF_RUN_CACHE"   # path to a per-run JSON cache; unset = no cache
READS = f"https://lm-api-reads.fantasy.espn.com/apis/v3/games/{GAME}/seasons/{SEASON}"
WRITES = "https://lm-api-writes.fantasy.espn.com/apis/v3/games/{g}/seasons/{s}/segments/0/leagues/{l}/transactions/"
EXPIRED_MSG = ("ESPN returned {code}: cookies expired or invalid. Re-copy espn_s2 and SWID from a logged-in "
               "browser (see README.md, 'Authentication').")

SLOTNAME = {0: "QB", 1: "TQB", 2: "RB", 3: "RB/WR", 4: "WR", 5: "WR/TE", 6: "TE", 7: "OP", 8: "DT", 9: "DE",
            10: "LB", 11: "DL", 12: "CB", 13: "S", 14: "DB", 15: "DP", 16: "D/ST", 17: "K", 18: "P", 19: "HC",
            20: "BE", 21: "IR", 23: "FLEX", 24: "ER", 25: "Rookie"}
POSNAME = {1: "QB", 2: "RB", 3: "WR", 4: "TE", 5: "K", 16: "D/ST", 7: "P", 9: "DT", 10: "DE", 11: "LB", 12: "CB", 13: "S", 14: "HC"}
BENCH, IR = 20, 21
NO_START = {"OUT", "INJURY_RESERVE", "SUSPENSION", "INACTIVE"}
BIG = 10**9

class CookiesExpired(SystemExit):
    pass

def calendar_season(now=None):
    """ESPN football seasonId: the year the NFL season starts (August onward)."""
    dt = now or datetime.now()
    return dt.year if dt.month >= 8 else dt.year - 1

# ---- per-run ESPN fetch cache (pro schedule, mStatus, rosters) ----------------
def _cache_load():
    raw = os.environ.get(CACHE_ENV)
    if not raw:
        return None, None
    path = Path(raw)
    try:
        return path, (json.loads(path.read_text()) if path.exists() else {})
    except Exception:
        return path, {}

def _cache_get(key):
    path, data = _cache_load()
    if data is None:
        return None
    return data[key] if key in data else None

def _cache_put(key, value):
    path, data = _cache_load()
    if path is None:
        return
    data[key] = value
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(path)
    except Exception:
        pass

def cache_invalidate(prefix=None):
    """Drop cached entries. prefix=None clears all; 'roster:' / 'mStatus:' drops one kind."""
    path, data = _cache_load()
    if path is None or data is None:
        return
    data = {} if prefix is None else {k: v for k, v in data.items() if not str(k).startswith(prefix)}
    try:
        path.write_text(json.dumps(data))
    except Exception:
        pass

def cache_invalidate_rosters():
    cache_invalidate("roster:")

def _restore_sched(cached):
    """JSON object keys are strings; pro_schedule / week lookups use int keys."""
    out = {}
    for k, v in (cached or {}).items():
        nk = int(k) if isinstance(k, str) and k.lstrip("-").isdigit() else k
        if isinstance(v, dict) and "games" in v:
            games = {}
            for w, gs in (v.get("games") or {}).items():
                wk = int(w) if isinstance(w, str) and w.lstrip("-").isdigit() else w
                games[wk] = gs
            out[nk] = {**v, "games": games}
        else:
            out[nk] = v
    return out

# ---- offseason gate -----------------------------------------------------------
def season_is_over(status):
    """True when the current scoring period is past ESPN's finalScoringPeriod, or the season is complete.

    Playoff weeks are part of finalScoringPeriod, so they are not cut off. Unknown/malformed
    status fails open (returns False) so an in-season job is never skipped by accident.
    """
    if not isinstance(status, dict):
        return False
    if status.get("isExpired") is True:
        return True
    latest, final = status.get("latestScoringPeriod"), status.get("finalScoringPeriod")
    try:
        if latest is not None and final is not None and int(latest) > int(final):
            return True
    except (TypeError, ValueError):
        return False
    return False

def season_gate(s=None, leagues=None):
    """One cheap mStatus check. Returns (kind, detail) where kind is IN_SEASON or OFFSEASON.

    On a fetch failure that is not an auth error, returns IN_SEASON so the job still runs.
    """
    try:
        leagues = leagues if leagues is not None else load_leagues()
        lids = [L["leagueId"] for L in (leagues.get("leagues") or [])]
        if not lids:
            return "IN_SEASON", "no leagues configured"
        close = False
        if s is None:
            s = session()
            close = True
        try:
            st = (league(s, lids[0], ["mStatus"]) or {}).get("status") or {}
        finally:
            if close:
                try:
                    s.close()
                except Exception:
                    pass
        detail = "latest=%s final=%s expired=%s" % (
            st.get("latestScoringPeriod"), st.get("finalScoringPeriod"), st.get("isExpired"))
        if season_is_over(st):
            return "OFFSEASON", detail
        return "IN_SEASON", detail
    except CookiesExpired:
        raise
    except SystemExit:
        return "IN_SEASON", "status check failed (setup); continuing"
    except Exception as e:
        return "IN_SEASON", "status check failed (%s); continuing" % type(e).__name__

def log_to(path, msg):
    print(msg, flush=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(msg + "\n")

def cookies():
    s2, swid = os.environ.get("ESPN_S2"), os.environ.get("ESPN_SWID")
    if s2 and swid:
        return {"espn_s2": s2, "SWID": swid, "espn_s2_expires": None}
    p = CFG["cookies_file"]
    if not p.exists():
        sys.exit(f"No ESPN cookies: set ESPN_S2/ESPN_SWID or create {p.name} (see README.md)")
    return json.loads(p.read_text(encoding="utf-8"))

def session():
    c = cookies()
    s = requests.Session()
    s.cookies.set("espn_s2", c["espn_s2"], domain=".espn.com")
    s.cookies.set("SWID", c["SWID"], domain=".espn.com")
    s.headers.update({"User-Agent": "Mozilla/5.0 fantasy-football-companion", "Accept": "application/json"})
    exp = c.get("espn_s2_expires")
    if exp and exp > 0 and exp - time.time() < 7 * 86400:
        print(f"WARNING: espn_s2 expires {time.strftime('%Y-%m-%d', time.localtime(exp))}; refresh soon.", file=sys.stderr)
    return s

def get(s, url, params=None, filt=None):
    h = {"x-fantasy-filter": json.dumps(filt)} if filt else {}
    for attempt in range(3):
        try:
            r = s.get(url, params=params, headers=h, timeout=60)
        except requests.RequestException:
            if attempt == 2: raise
            time.sleep(5 * (attempt + 1)); continue
        if r.status_code in (401, 403):
            print(EXPIRED_MSG.format(code=r.status_code), file=sys.stderr)
            raise CookiesExpired(2)
        if r.status_code >= 500 and attempt < 2:
            time.sleep(5 * (attempt + 1)); continue
        r.raise_for_status()
        return r.json()

def league_url(lid): return f"{READS}/segments/0/leagues/{lid}"

def league(s, lid, views, **params):
    views = list(views)
    if views == ["mStatus"] and not params:
        key = "mStatus:%s" % lid
        cached = _cache_get(key)
        if cached is not None:
            return cached
        j = get(s, league_url(lid), params=[("view", "mStatus")])
        _cache_put(key, j)
        return j
    return get(s, league_url(lid), params=[("view", v) for v in views] + list(params.items()))

def load_leagues():
    """Teams to manage: config.json "leagues" (or FF_LEAGUE_ID/FF_TEAM_ID) if set, else data/leagues.json from discover.
    Returns {"leagues": [{"leagueId", "teamId", "league", "team"}, ...]}."""
    if CFG.get("leagues"):
        out = []
        for i, L in enumerate(CFG["leagues"], 1):
            lid, tid = int(L.get("league_id") or 0), int(L.get("team_id") or 0)
            if not lid or not tid:
                sys.exit("Each entry in config.json \"leagues\" needs league_id and team_id. See README.md.")
            label = L.get("name") or f"League {i}"
            out.append({"leagueId": lid, "teamId": tid, "league": label, "team": L.get("team_name") or "my team"})
        return {"leagues": out}
    if not LEAGUES_PATH.exists():
        sys.exit("No leagues configured: add them to config.json, set FF_LEAGUE_ID/FF_TEAM_ID, "
                 "or run: python -m ff_companion.discover")
    return json.loads(LEAGUES_PATH.read_text(encoding="utf-8"))

def ensure_dirs():
    LOGDIR.mkdir(parents=True, exist_ok=True); REPORTS.mkdir(parents=True, exist_ok=True)

def pro_schedule(s):
    cached = _cache_get("pro_schedule")
    if cached is not None:
        return _restore_sched(cached)
    j = get(s, READS, params={"view": "proTeamSchedules_wl"})
    out = {}
    for t in j["settings"]["proTeams"]:
        out[t["id"]] = {"abbrev": t["abbrev"], "bye": t.get("byeWeek"),
                        "games": {int(w): [g["date"] for g in gs] for w, gs in (t.get("proGamesByScoringPeriod") or {}).items()}}
    _cache_put("pro_schedule", out)
    return out

def week_started(sched, week, now_ms=None):
    now_ms = now_ms or time.time() * 1000
    return any(d <= now_ms for t in sched.values() for d in t["games"].get(week, []))

def proj_week(p, week):
    """ESPN weekly projection (statSource 1, split 1) in league scoring, or None."""
    for st in p.get("stats") or []:
        if st.get("statSourceId") == 1 and st.get("statSplitTypeId") == 1 and st.get("scoringPeriodId") == week and st.get("seasonId") == SEASON:
            return st.get("appliedTotal") or 0.0
    return None

def actual_season(p):
    for st in p.get("stats") or []:
        if st.get("statSourceId") == 0 and st.get("statSplitTypeId") == 0 and st.get("seasonId") == SEASON:
            return st.get("appliedTotal") or 0.0, st.get("appliedAverage") or 0.0
    return 0.0, 0.0

def ros_ppg(p):
    """Rest-of-season projected points per game (ESPN id 10{season}), blended with actual per-game."""
    proj = None
    for st in p.get("stats") or []:
        if st.get("statSourceId") == 1 and st.get("statSplitTypeId") == 0 and st.get("seasonId") == SEASON:
            proj = st.get("appliedAverage")
    _, act = actual_season(p)
    if proj is None: return act or 0.0
    return 0.75 * proj + 0.25 * act if act else proj

def player_row(entry_or_pe, slot=None):
    pe = entry_or_pe.get("playerPoolEntry", entry_or_pe)
    p = pe["player"]
    return {"id": p["id"], "name": p["fullName"], "pos": POSNAME.get(p.get("defaultPositionId"), str(p.get("defaultPositionId"))),
            "posId": p.get("defaultPositionId"), "elig": p.get("eligibleSlots") or [], "pro": p.get("proTeamId"),
            "inj": p.get("injuryStatus") or "ACTIVE", "injured": bool(p.get("injured")), "slot": slot,
            "lineupLocked": bool(pe.get("lineupLocked")), "status": entry_or_pe.get("status") or pe.get("status"),
            "waiverDate": pe.get("waiverProcessDate"), "own": (p.get("ownership") or {}).get("percentOwned"), "raw": p}

def team_roster(s, lid, tid, week, refresh=False):
    key = "roster:%s:%s:%s" % (lid, tid, week)
    if not refresh:
        cached = _cache_get(key)
        if cached is not None:
            return cached["j"], cached["players"]
    j = league(s, lid, ["mRoster", "mTeam", "mStatus", "mSettings"], scoringPeriodId=week, forTeamId=tid, _=int(time.time() * 1000))
    t = next(x for x in j["teams"] if x["id"] == tid)
    players = [player_row(e, e["lineupSlotId"]) for e in t["roster"]["entries"]]
    _cache_put(key, {"j": j, "players": players})
    return j, players

def eff_proj(p, week, sched):
    """Projection used for lineup decisions: 0 on bye / no game / OUT-IR-SUSP-INACTIVE; DOUBTFUL scaled by doubtful_factor."""
    if not sched.get(p["pro"], {}).get("games", {}).get(week): return 0.0
    if p["inj"] in NO_START: return 0.0
    v = proj_week(p["raw"], week) or 0.0
    if p["inj"] == "DOUBTFUL": v *= float(CFG.get("doubtful_factor", 0.5))
    return max(v, 0.0)

def acc_cfg():
    """Lineup-accuracy settings (config.json "accuracy", merged over the defaults in config.py)."""
    return CFG.get("accuracy") or {}

# ---- Sleeper public projections (free, no login; ESPN cookies are never sent there) ----------------------------
_SUFFIX = {"jr", "sr", "ii", "iii", "iv", "v"}
TEAM_ALIAS = {"WSH": "WAS", "JAC": "JAX", "LA": "LAR", "OAK": "LV", "SD": "LAC"}

def norm_name(n):
    n = (n or "").lower().replace(".", "").replace("'", "").replace("\u2019", "").replace("-", " ")
    return " ".join(w for w in n.split() if w not in _SUFFIX)

def norm_team(t):
    t = (t or "").upper()
    return TEAM_ALIAS.get(t, t)

def sleeper_rows(payload, key="pts_half_ppr"):
    """Sleeper projection list -> compact rows [name, pos, team, pts] (DEF rows use name '' and pos 'D/ST')."""
    rows = []
    for it in payload or []:
        try:
            pts = (it.get("stats") or {}).get(key)
            if pts is None: continue
            pl = it.get("player") or {}
            pos = pl.get("position") or ""
            team = norm_team(it.get("team") or pl.get("team"))
            if pos == "DEF":
                rows.append(["", "D/ST", team or norm_team(it.get("player_id")), float(pts)])
            elif pos in ("QB", "RB", "WR", "TE"):
                rows.append([norm_name(f"{pl.get('first_name', '')} {pl.get('last_name', '')}"), pos, team, float(pts)])
        except Exception:
            continue
    return rows

def sleeper_index(rows):
    return {(r[0], r[1], r[2]): r[3] for r in rows or []}

def fetch_sleeper(week, acc=None, http_get=None):
    """Sleeper weekly projections as an index {(name, pos, team): pts}, fetched at most once per run (per-run cache).
    Returns None when disabled or on any failure (callers fall back to ESPN only; never fatal)."""
    sc = (acc if acc is not None else acc_cfg()).get("sleeper") or {}
    if not sc.get("enabled") or float(sc.get("weight") or 0) <= 0: return None
    key = f"sleeper:{SEASON}:{week}"
    cached = _cache_get(key)
    if cached is not None:
        return None if cached == "FAILED" else sleeper_index(cached)
    try:
        url = sc["url"].format(season=SEASON, week=week)
        r = (http_get or requests.get)(url, timeout=float(sc.get("timeout") or 20),
                                      headers={"User-Agent": "fantasy-football-companion", "Accept": "application/json"})
        r.raise_for_status()
        rows = sleeper_rows(r.json(), sc.get("scoring_key") or "pts_half_ppr")
        if not rows: raise ValueError("no projections")
    except Exception as e:
        print(f"WARNING: Sleeper projections unavailable ({type(e).__name__}); using ESPN only", file=sys.stderr)
        _cache_put(key, "FAILED")
        return None
    _cache_put(key, rows)
    return sleeper_index(rows)

def sleeper_lookup(idx, p, sched):
    """Sleeper points for an ESPN player row, matched on name + team + position; None when there is no match."""
    if not idx: return None
    team = norm_team((sched.get(p.get("pro"), {}) or {}).get("abbrev"))
    if p.get("pos") == "D/ST": return idx.get(("", "D/ST", team))
    return idx.get((norm_name(p.get("name")), p.get("pos"), team))

def inj_factor(p, acc):
    return float(CFG.get("doubtful_factor", 0.5)) if p["inj"] == "DOUBTFUL" else 1.0

def lineup_proj(p, week, sched, acc=None, sleeper=None, detail=None):
    """Projection used for START/SIT decisions: 0 on bye / no game / OUT-IR-SUSP-INACTIVE; otherwise ESPN blended with
    Sleeper (weight accuracy.sleeper.weight; ESPN alone when Sleeper has no match), then the injury factor.
    `detail` (dict) receives espn / sleeper / blend / factor for logging. eff_proj (ESPN only) is still used for waivers."""
    acc = acc if acc is not None else acc_cfg()
    d = detail if detail is not None else {}
    d.update({"espn": 0.0, "sleeper": None, "blend": 0.0, "factor": 1.0})
    if not sched.get(p["pro"], {}).get("games", {}).get(week): return 0.0
    if p["inj"] in NO_START: return 0.0
    espn = proj_week(p["raw"], week) or 0.0
    d["espn"] = espn
    v = espn
    sl = sleeper_lookup(sleeper, p, sched) if sleeper else None
    if sl is not None:
        d["sleeper"] = sl
        wt = min(1.0, max(0.0, float((acc.get("sleeper") or {}).get("weight") or 0)))
        if espn > 0 and sl > 0: v = (1 - wt) * espn + wt * sl
    d["blend"] = v
    f = inj_factor(p, acc)
    d["factor"] = f
    return max(v * f, 0.0)

def is_locked(p, week, sched, now_ms=None):
    now_ms = now_ms or time.time() * 1000
    if p.get("lineupLocked"): return True
    return any(d <= now_ms + 60000 for d in sched.get(p["pro"], {}).get("games", {}).get(week, []))

def hungarian(a):
    n, m = len(a), len(a[0])
    u=[0]*(n+1); v=[0]*(m+1); p=[0]*(m+1); way=[0]*(m+1)
    for i in range(1, n+1):
        p[0]=i; j0=0; minv=[float('inf')]*(m+1); used=[False]*(m+1)
        while True:
            used[j0]=True; i0=p[j0]; delta=float('inf'); j1=0
            for j in range(1, m+1):
                if not used[j]:
                    cur=a[i0-1][j-1]-u[i0]-v[j]
                    if cur<minv[j]: minv[j]=cur; way[j]=j0
                    if minv[j]<delta: delta=minv[j]; j1=j
            for j in range(m+1):
                if used[j]: u[p[j]]+=delta; v[j]-=delta
                else: minv[j]-=delta
            j0=j1
            if p[j0]==0: break
        while True:
            j1=way[j0]; p[j0]=p[j1]; j0=j1
            if j0==0: break
    ans=[None]*n
    for j in range(1, m+1):
        if p[j]: ans[p[j]-1]=j-1
    return ans

def active_slots(slot_counts):
    return {int(k): v for k, v in slot_counts.items() if v and int(k) not in (BENCH, IR)}

def optimize(players, slot_counts, weights, locked=frozenset()):
    """Best lineup: maximise sum of weights in active slots. players exclude IR-slot players.
    locked player ids keep their current slot. Returns ({pid: slot}, projected_total)."""
    act = active_slots(slot_counts)
    inst = [sl for sl, c in sorted(act.items()) for _ in range(c)] + [BENCH] * max(1, len(players))
    rows = []
    for p in players:
        w = weights.get(p["id"], 0.0); row = []
        for sl in inst:
            stay = 1 if p["slot"] == sl else 0
            if p["id"] in locked and p["slot"] != sl: row.append(BIG); continue
            if sl == BENCH: row.append(-stay); continue
            if sl not in p["elig"]: row.append(BIG); continue
            row.append(-(w * 1000) - stay)
        rows.append(row)
    if not rows: return {}, 0.0
    asg = hungarian(rows); desired = {}; total = 0.0
    for i, p in enumerate(players):
        if rows[i][asg[i]] >= BIG: raise RuntimeError(f"infeasible lineup for {p['name']}")
        desired[p["id"]] = inst[asg[i]]
        if inst[asg[i]] != BENCH: total += weights.get(p["id"], 0.0)
    return desired, round(total, 2)

# ---- LINEUP-ONLY GUARD ------------------------------------------------------------------------
ALLOWED_TX_TYPES = {"ROSTER"}            # current-week lineup change only
ALLOWED_PAYLOAD_KEYS = {"isLeagueManager", "teamId", "type", "scoringPeriodId", "executionType", "items"}
ALLOWED_ITEM_KEYS = {"playerId", "type", "fromLineupSlotId", "toLineupSlotId"}

class GuardRefused(Exception):
    pass

def guard_lineup_payload(payload, team_id, roster, slot_counts, locked):
    """Raise GuardRefused unless payload is a lineup-only move for team_id. roster = list of freshly read
    player rows for that team/week; slot_counts = league lineupSlotCounts; locked = set of locked player ids."""
    def no(why): raise GuardRefused(f"GUARD REFUSED: {why}")
    if not isinstance(payload, dict): no("payload not a dict")
    extra = set(payload) - ALLOWED_PAYLOAD_KEYS
    if extra: no(f"unexpected payload keys {sorted(extra)}")
    if payload.get("type") not in ALLOWED_TX_TYPES: no(f"transaction type {payload.get('type')!r} is not a lineup move")
    if payload.get("teamId") != team_id: no(f"teamId {payload.get('teamId')!r} != own team")
    if payload.get("isLeagueManager") not in (False, None): no("isLeagueManager must be False")
    if payload.get("executionType") != "EXECUTE": no("executionType must be EXECUTE")
    if not isinstance(payload.get("scoringPeriodId"), int): no("scoringPeriodId missing")
    if not roster: no("no current roster supplied")
    allowed = set(active_slots(slot_counts)) | {BENCH}
    cur = {p["id"]: p for p in roster}
    items = payload.get("items")
    if not isinstance(items, list) or not items: no("no items")
    for it in items:
        if not isinstance(it, dict): no("item not a dict")
        extra = set(it) - ALLOWED_ITEM_KEYS
        if extra: no(f"unexpected item keys {sorted(extra)}")
        if it.get("type") != "LINEUP": no(f"item type {it.get('type')!r} is not LINEUP")
        pid, fr, to = it.get("playerId"), it.get("fromLineupSlotId"), it.get("toLineupSlotId")
        if pid not in cur: no(f"player {pid} is not on the current roster")
        if fr not in allowed or to not in allowed: no(f"player {pid} slot {fr}->{to} touches IR/invalid slot")
        if cur[pid]["slot"] != fr: no(f"player {pid} fromLineupSlotId {fr} != current slot {cur[pid]['slot']}")
        if to != BENCH and to not in cur[pid]["elig"]: no(f"player {pid} not eligible for slot {to}")
        if pid in locked: no(f"player {pid} is locked (game started)")
        if fr == to: no(f"player {pid} no-op move")
    return True

class Posted:
    """Minimal stand-in for requests.Response (status_code / text / json), used when a write already landed."""
    def __init__(self, status_code, text="", payload=None, already=False):
        self.status_code = status_code
        self.text = text
        self._payload = payload or {}
        self.already = already
    def json(self):
        if self._payload:
            return self._payload
        return {"already": True, "status": "SUCCESS"} if self.already else {}

def post_espn(s, url, payload, landed_check=None, timeout=60, backoff=3):
    """POST once. On a network error or 5xx, check whether the transaction already landed;
    if not, wait `backoff` seconds and retry once. Never retries 4xx."""
    def landed():
        if not landed_check:
            return False
        try:
            cache_invalidate_rosters()
            return bool(landed_check())
        except Exception:
            return False

    def send():
        return s.post(url, json=payload, timeout=timeout, headers={"content-type": "application/json"})

    need_retry = False
    try:
        r = send()
    except requests.RequestException:
        need_retry = True
        r = None
    else:
        if r.status_code >= 500:
            need_retry = True
        else:
            if 200 <= r.status_code < 300:
                cache_invalidate_rosters()
            return r

    if landed():
        return Posted(200, "already landed", already=True)
    time.sleep(backoff)
    if landed():
        return Posted(200, "already landed", already=True)
    try:
        r = send()
    except requests.RequestException:
        if landed():
            return Posted(200, "already landed", already=True)
        raise
    if 200 <= getattr(r, "status_code", 0) < 300 or getattr(r, "status_code", 0) >= 500:
        cache_invalidate_rosters()
    return r

def lineup_items_landed(s, lid, tid, week, items):
    """True when every lineup item's player is already in toLineupSlotId (fresh roster read)."""
    _, ros = team_roster(s, lid, tid, week, refresh=True)
    cur = {p["id"]: p["slot"] for p in ros}
    return all(cur.get(it["playerId"]) == it["toLineupSlotId"] for it in (items or []))

def post_lineup(s, lid, payload, team_id, roster, slot_counts, locked, dry=False):
    guard_lineup_payload(payload, team_id, roster, slot_counts, locked)   # raises -> nothing sent
    if dry: return {"status": "dry", "body": "guard OK, not sent"}
    url = WRITES.format(g=GAME, s=SEASON, l=lid)
    items = payload.get("items") or []
    week = payload.get("scoringPeriodId")
    r = post_espn(s, url, payload, landed_check=lambda: lineup_items_landed(s, lid, team_id, week, items))
    if r.status_code in (401, 403):
        print(EXPIRED_MSG.format(code=r.status_code), file=sys.stderr)
    return {"status": r.status_code, "body": r.text[:600]}

def now_str(): return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
