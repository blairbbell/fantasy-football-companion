"""suggest - lineup SUGGESTIONS sent through the notification hook. Never sends anything to ESPN.

IR-slot suggestion: a player sitting in an IR slot whose ESPN status is playable again (not OUT / IR / SUSPENDED /
INACTIVE) and who would start for you (lineup gain >= accuracy.ir_suggest.min_gain). The message names him, the starter
he'd push out of the best lineup (with projections) and, if the roster is full, the lowest-value bench player as a
suggested drop. You make the move in ESPN yourself if you agree.
Each suggestion is sent at most once per player per week (state: data/reports/suggest_state.json).

Usage:  python -m ff_companion.suggest plan [--week N]     dry run: print what it would send (no notification, no state)
        python -m ff_companion.suggest run [--lookahead]   current week, or the upcoming week with --lookahead
Config: config.json -> "accuracy": {"ir_suggest": {"enabled": true, "min_gain": 0.5}}"""
import json, sys, time
from datetime import datetime
from .config import CFG
from .espn_common import (LOGDIR, REPORTS, SLOTNAME, BENCH, IR, NO_START, session, league, load_leagues, team_roster,
                          pro_schedule, week_started, lineup_proj, fetch_sleeper, is_locked, optimize, notify, now_str, log_to, ensure_dirs)
from .autofill import get_cfg, protected_for, upcoming_week, roster_full, drop_candidates, enrich

STATE = REPORTS / "suggest_state.json"
LOG = LOGDIR / f"suggest_{datetime.now():%Y%m%d}.log"

def log(m): log_to(LOG, m)

def acc():
    return CFG.get("accuracy") or {}

# ---------------------------------------------------------------- pure logic (unit-tested) ----------------------
def ir_slot_candidates(roster, slots, w, locked, min_gain=0.5):
    """Players in an IR slot who are playable (w > 0: not OUT/IR/SUSP/INACTIVE and has a game) and would start.
    roster = all rows incl. IR slot; w = lineup projection by id (IR players included).
    -> [{"p", "proj", "slot", "beats" (starter pushed out or None), "beats_proj", "gain"}] best first."""
    movable = [p for p in roster if p["slot"] != IR]
    base, base_total = optimize(movable, slots, w, locked)
    out = []
    for p in roster:
        if p["slot"] != IR or p["inj"] in NO_START or w.get(p["id"], 0) <= 0: continue
        sim = movable + [{**p, "slot": BENCH}]
        des, tot = optimize(sim, slots, w, locked)
        gain = round(tot - base_total, 2)
        if des[p["id"]] == BENCH or gain < min_gain: continue
        out_of_lineup = [q for q in movable if base[q["id"]] != BENCH and des[q["id"]] == BENCH]
        beats = min(out_of_lineup, key=lambda q: w.get(q["id"], 0)) if out_of_lineup else None
        out.append({"p": p, "proj": round(w[p["id"]], 1), "slot": des[p["id"]], "beats": beats,
                    "beats_proj": round(w.get(beats["id"], 0), 1) if beats else None, "gain": gain})
    out.sort(key=lambda c: -c["gain"])
    return out

def once_key(kind, lid, week, pid): return f"{kind}|{lid}|{week}|{pid}"

def load_state():
    try: st = json.loads(STATE.read_text(encoding="utf-8"))
    except Exception: st = {}
    st.setdefault("sent", {}); return st

def save_state(st, cur_week):
    st["sent"] = {k: v for k, v in st["sent"].items() if int(k.split("|")[2]) >= cur_week - 2}
    REPORTS.mkdir(parents=True, exist_ok=True); STATE.write_text(json.dumps(st, indent=1), encoding="utf-8")

def nm(p): return f"{p['name']} ({p['pos']})"

def drop_text(drops):
    if drops is None: return "open roster spot, no drop needed"
    if not drops: return "roster is full and nobody on the bench is safe to drop - pick a drop yourself"
    d = drops[0]
    return f"roster is full: suggested drop {nm(d['p'])} ({d['why']})"

def player_proj(p, week, sched, ctx):
    return lineup_proj(p, week, sched, acc(), ctx.get("sleeper"))   # same START/SIT projection as set_lineups

def week_context(week):
    return {"sleeper": fetch_sleeper(week, acc())}

# ---------------------------------------------------------------- main ------------------------------------------
def team_suggestions(s, L, week, final, sched, ctx, afc, now_ms):
    j, ros = team_roster(s, L["leagueId"], L["teamId"], week)
    slots = j["settings"]["rosterSettings"]["lineupSlotCounts"]
    prot = protected_for(afc, L["leagueId"])
    w = {p["id"]: player_proj(p, week, sched, ctx) for p in ros}
    movable = [p for p in ros if p["slot"] != IR]
    locked = {p["id"] for p in movable if is_locked(p, week, sched, now_ms)}
    for p in ros: enrich(p, week, final, sched)
    msgs = []
    ir_cfg = acc().get("ir_suggest") or {}
    if ir_cfg.get("enabled", True):
        for c in ir_slot_candidates(ros, slots, w, locked, float(ir_cfg.get("min_gain", 0.5))):
            p, b = c["p"], c["beats"]
            drops = drop_candidates(movable, p, slots, week, final, sched, now_ms, prot, afc) if roster_full(movable, slots) else None
            txt = (f"{nm(p)} is {p['inj'].lower()} but parked in an IR slot. Projected {c['proj']} wk{week}"
                   + (f" vs {nm(b)} at {SLOTNAME.get(b['slot'], b['slot'])} {c['beats_proj']}" if b else "")
                   + f" (+{c['gain']} lineup). Move him off IR in ESPN; {drop_text(drops)}.")
            msgs.append((once_key("ir", L["leagueId"], week, p["id"]), txt))
    return msgs

def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "plan"
    if mode not in ("plan", "run"): sys.exit(__doc__)
    ensure_dirs()
    afc = get_cfg()
    week_arg = int(sys.argv[sys.argv.index("--week") + 1]) if "--week" in sys.argv else None
    lookahead = "--lookahead" in sys.argv
    live = mode == "run" and not week_arg
    s = session(); sched = pro_schedule(s); st = load_state(); now_ms = int(time.time() * 1000)
    report = {"mode": mode, "time": now_str(), "teams": []}; cur_week = None; ctx = {}
    for L in load_leagues()["leagues"]:
        entry = {"league": L.get("league"), "team": L.get("team")}
        try:
            stat = league(s, L["leagueId"], ["mStatus"])["status"]; current, final = stat["latestScoringPeriod"], stat["finalScoringPeriod"]
            cur_week = current
            week = week_arg or (upcoming_week(current, final, week_started(sched, current)) if lookahead else current)
            if week not in ctx: ctx[week] = week_context(week)
            log(f"== {now_str()} suggest {mode} | {L.get('league')} / {L.get('team')} | week {week} (current {current})")
            msgs = team_suggestions(s, L, week, final, sched, ctx[week], afc, now_ms)
            new = [(k, t) for k, t in msgs if k not in st["sent"]]
            for k, t in msgs: log(f"  {'NEW ' if (k, t) in new else 'sent before, skip: '}{t}")
            if not msgs: log("  no suggestions")
            entry.update({"suggestions": [t for _, t in msgs], "new": [t for _, t in new], "status": "ok"})
            if new and live:
                label = L.get("team") or L.get("league") or "team"
                body = f"wk{week}: " + " | ".join(t for _, t in new)
                log(f"  notify: {notify(f'FF suggestion: {label}', body[:900])}")
                for k, _ in new: st["sent"][k] = now_str()
            elif new:
                log("  (dry run: would notify the NEW lines above)")
        except SystemExit:
            raise
        except Exception as e:
            log(f"  EXCEPTION {type(e).__name__}: {str(e)[:200]}"); entry.update({"status": "fail", "err": str(e)[:200]})
        report["teams"].append(entry)
    if live and cur_week is not None: save_state(st, cur_week)
    (REPORTS / f"suggest_{mode}_latest.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    fails = sum(1 for t in report["teams"] if t.get("status") == "fail")
    log(f"DONE suggest {mode} errors={fails}")
    if fails: sys.exit(1)

if __name__ == "__main__":
    main()
