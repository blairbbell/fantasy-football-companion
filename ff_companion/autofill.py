"""autofill - narrow, optional "nobody to play" fix for every ESPN football team (OFF by default; set autofill.enabled).

WHEN IT ACTS: only if, after the best-lineup logic, a required starting slot (QB/RB/WR/TE/FLEX/D/ST) would be empty or
held only by a player who is on bye / has no game / is OUT / IR / SUSPENDED / INACTIVE, and no bench player can fill it.
WHAT IT DOES: adds the best available player for that slot (by that week's ESPN projection, game not started), and if the
roster is full either moves an IR-eligible bench player to an open IR slot or drops the lowest-value bench player.
SAFETY: its own guard (guard_autofill_payload) allows ONLY: one ADD (+ at most one DROP) of the planned players, or one
bench->IR move; never a starter, IR-slot player, protected / high-ownership / locked player; never a trade. Max moves per
team per week (default 2). The lineup-only guard in espn_common.py is untouched; set_lineups never adds or drops.

Usage:  python -m ff_companion.autofill plan [--week N]   dry run (no writes, no notification); --week previews a future week
        python -m ff_companion.autofill run               current week; executes allowed moves, notifies per move/failure
        python -m ff_companion.autofill run --lookahead   look-ahead (e.g. Tuesday): same logic for the UPCOMING week (the one
                                                          whose lineup is next); shares the per-league per-week move cap
        python -m ff_companion.autofill plan --lookahead  dry run of the look-ahead
        python -m ff_companion.autofill settle            after a waiver claim: report/clear pending claims; prints NEEDS_LINEUP=1 if one landed
Config: config.json -> "autofill": {enabled, own_pct_protect, max_moves_per_team_week, min_add_proj, waiver_process_hour,
        waiver_process_tz, settle_hours, protected: ["Player Name" | playerId, ...] or {"<league_id>": [...]}}"""
import json, sys, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from .config import CFG
from .espn_common import (LOGDIR, REPORTS, SEASON, GAME, WRITES, SLOTNAME, BENCH, IR, NO_START, session, get, league,
                          league_url, load_leagues, team_roster, pro_schedule, week_started, eff_proj, ros_ppg, is_locked,
                          optimize, active_slots, notify, now_str, log_to, ensure_dirs, post_espn)
from .waivers import games_left, INJ_FACTOR, free_agents

STATE = REPORTS / "autofill_state.json"
LOG = LOGDIR / f"autofill_{datetime.now():%Y%m%d}.log"
DEFAULTS = {"enabled": False, "own_pct_protect": 70.0, "max_moves_per_team_week": 2, "min_add_proj": 1.0,
            "waiver_process_hour": 3, "waiver_process_tz": "America/New_York", "settle_hours": 8, "protected": []}
LONG_TERM = ("INJURY_RESERVE", "SUSPENSION")      # preferred drops (when no IR slot is open)
IR_FLAGS = ("INJURY_RESERVE", "OUT")              # tags ESPN accepts for an IR-slot move
START_MARGIN_MS = 30 * 60 * 1000                  # a candidate's game must start at least 30 min from now

def log(m): log_to(LOG, m)

def get_cfg():
    c = dict(DEFAULTS); c.update(CFG.get("autofill") or {}); return c

def protected_for(cfg, league_id):
    p = cfg.get("protected") or []
    return set(p.get(str(league_id), []) if isinstance(p, dict) else p)

# ---------------------------------------------------------------- pure decision logic (unit-tested) ----------
def avail(p, week, sched):
    """Can this player actually score this week? Needs a game and no no-start injury tag."""
    return bool(sched.get(p["pro"], {}).get("games", {}).get(week)) and p["inj"] not in NO_START

def weights(players, week, sched):
    # tiny bonus so an available 0-projection player always beats an unavailable one for a slot
    return {p["id"]: (eff_proj(p, week, sched) + 0.01) if avail(p, week, sched) else 0.0 for p in players}

def analyse_lineup(roster, slots, week, sched, now_ms):
    """-> (desired, deficits {slot: n_missing}, locked ids, weights). A slot is 'missing' a player when fewer than its
    count of AVAILABLE players are assigned to it; a slot held by a locked unavailable player is un-fixable and ignored."""
    movable = [p for p in roster if p["slot"] != IR]
    w = weights(movable, week, sched)
    locked = {p["id"] for p in movable if is_locked(p, week, sched, now_ms)}
    desired, _ = optimize(movable, slots, w, locked)
    deficits = {}
    for sl, c in active_slots(slots).items():
        holders = [p for p in movable if desired[p["id"]] == sl]
        good = sum(1 for p in holders if avail(p, week, sched))
        stuck = sum(1 for p in holders if not avail(p, week, sched) and p["id"] in locked)
        if c - good - stuck > 0: deficits[sl] = c - good - stuck
    return desired, deficits, locked, w

def move_key(league_id, week):
    """Per-league per-week move counter key, shared by the Thursday, Sunday and Tuesday look-ahead runs."""
    return f"{league_id}|{week}"

def upcoming_week(current, final, current_started):
    """The week whose lineup is next: `current` once ESPN has rolled over (normal by Tuesday 8 AM), else current + 1."""
    return current + 1 if (current_started and current < final) else current

def game_start(p, week, sched):
    g = sched.get(p["pro"], {}).get("games", {}).get(week) or []
    return min(g) if g else None

def next_process_ms(now_ms, days, hour, tz="America/New_York"):
    """Next waiver run (ESPN day list, `hour` o'clock in `tz`) strictly after now."""
    now = datetime.fromtimestamp(now_ms / 1000, ZoneInfo(tz))
    for add in range(0, 9):
        d = (now + timedelta(days=add)).replace(hour=hour, minute=0, second=0, microsecond=0)
        if d > now and d.strftime("%A").upper() in set(days or []):
            return int(d.timestamp() * 1000)
    return None

def claim_in_time(add, week, sched, now_ms, days, cfg):
    """A waiver claim helps only if it processes (and the daily check can start him) before his game."""
    nxt = next_process_ms(now_ms, days, cfg["waiver_process_hour"], cfg["waiver_process_tz"]); gs = game_start(add, week, sched)
    return bool(nxt and gs and gs > nxt + cfg["settle_hours"] * 3600 * 1000)

def is_protected(p, protected_names, cfg):
    own = p.get("own")
    if own is None: return True                      # unknown ownership -> treat as a stud
    if own > cfg["own_pct_protect"]: return True
    return p["id"] in protected_names or p["name"] in protected_names

def ros_value(p, week, final, sched):
    return ros_ppg(p["raw"]) * INJ_FACTOR.get(p["inj"], 1.0) * games_left(p["pro"], sched, week, final)

def why_out(p, week, sched):
    """Short reason a player can't play in `week`: bye, no game, or his injury tag."""
    if p["inj"] in NO_START: return p["inj"].replace("INJURY_RESERVE", "IR").lower()
    return "bye" if sched.get(p["pro"], {}).get("bye") == week else "no game"

def pick_add(slot, fas, roster_ids, week, sched, now_ms, days, cfg):
    """Best add for a missing slot: free agents first (instant), waiver claims only when no free agent qualifies
    and the claim will process in time. Returns (candidate, kind) or (None, reason)."""
    fa, wv, why = [], [], []
    for a in fas:
        if a["id"] in roster_ids or slot not in a["elig"]: continue
        if a["inj"] in NO_START or a["inj"] == "DOUBTFUL" or not avail(a, week, sched): continue
        if a.get("lineupLocked") or is_locked(a, week, sched, now_ms + START_MARGIN_MS): continue
        v = eff_proj(a, week, sched)
        if v < cfg["min_add_proj"]: continue
        key = (-v, -(a.get("own") or 0))
        if a.get("status") == "FREEAGENT": fa.append((key, a))
        elif a.get("status") == "WAIVERS":
            if claim_in_time(a, week, sched, now_ms, days, cfg): wv.append((key, a))
            else: why.append(f"{a['name']} is on waivers and a claim would not process before his game")
    for pool, kind in ((fa, "FA"), (wv, "WAIVER")):
        if pool: pool.sort(key=lambda x: x[0]); return pool[0][1], kind
    return None, ("; ".join(why[:2]) or f"no eligible {SLOTNAME.get(slot, slot)} with a projection >= {cfg['min_add_proj']}")

def roster_full(roster, slots):
    cap = sum(active_slots(slots).values()) + slots.get(str(BENCH), 0)
    return len([p for p in roster if p["slot"] != IR]) >= cap

def ir_open(roster, slots): return slots.get(str(IR), 0) - len([p for p in roster if p["slot"] == IR])

def pick_ir(roster, slots, week, sched, now_ms):
    """Bench player ESPN lets us park on an open IR slot instead of dropping anybody (most severe first)."""
    if ir_open(roster, slots) <= 0: return None
    c = [p for p in roster if p["slot"] == BENCH and p["inj"] in IR_FLAGS and IR in (p.get("elig") or [])
         and not is_locked(p, week, sched, now_ms)]
    c.sort(key=lambda p: (IR_FLAGS.index(p["inj"]), p.get("own") or 0))
    return c[0] if c else None

def drop_candidates(roster, add, slots, week, final, sched, now_ms, protected_names, cfg):
    """Ordered list (best drop first) of droppable players, each with a reason. Never: IR-slot players, anyone starting in
    the new lineup, the added player, locked players, protected / high-ownership players, or a drop that opens a new hole."""
    sim = roster + [{**add, "slot": BENCH}]
    desired, after, locked, _ = analyse_lineup(sim, slots, week, sched, now_ms)
    out = []
    for p in roster:
        if p["slot"] != BENCH or desired[p["id"]] != BENCH or p["id"] in locked or p.get("txLocked") or p["id"] == add["id"]: continue
        if is_protected(p, protected_names, cfg): continue
        _, d2, _, _ = analyse_lineup([q for q in sim if q["id"] != p["id"]], slots, week, sched, now_ms)
        if sum(d2.values()) > sum(after.values()): continue
        v = ros_value(p, week, final, sched) + 0.3 * (p.get("own") or 0)
        tier = 0 if p["inj"] in LONG_TERM else 1
        why = (f"out long-term ({p['inj'].replace('INJURY_RESERVE','IR').lower()})" if tier == 0 else "lowest rest-of-season value on the bench")
        out.append({"p": p, "tier": tier, "value": round(v, 1), "why": why})
    out.sort(key=lambda d: (d["tier"], d["value"]))
    return out

def plan_team(roster, slots, week, final, sched, fas_for, cfg, now_ms, moves_used, protected_names, waiver_days=None, allow_ir=True):
    """Decide up to (cap - moves_used) moves. fas_for(slot)->enriched free-agent rows. Pure apart from fas_for."""
    roster = [dict(p) for p in roster]; actions, notes, skipped = [], [], set()
    cap = max(0, int(cfg["max_moves_per_team_week"]) - moves_used)
    first = None
    while True:
        desired, deficits, locked, _ = analyse_lineup(roster, slots, week, sched, now_ms)
        if first is None: first = dict(deficits)
        todo = [sl for sl in sorted(deficits, key=lambda x: (x == 23, x)) if sl not in skipped]
        if not todo: break
        if len(actions) >= cap:
            notes.append(f"move cap reached ({cfg['max_moves_per_team_week']}/team/week); still missing "
                         + ", ".join(SLOTNAME.get(s, s) for s in todo)); break
        sl = todo[0]
        add, kind = pick_add(sl, fas_for(sl), {p["id"] for p in roster}, week, sched, now_ms, waiver_days, cfg)
        if add is None:
            notes.append(f"{SLOTNAME.get(sl, sl)}: {kind}"); skipped.add(sl); continue
        because = [f"{p['name']} ({why_out(p, week, sched)})" for p in roster if desired.get(p["id"]) == sl and not avail(p, week, sched) and p["slot"] != IR]
        act = {"slot": sl, "add": add, "kind": kind, "ir": None, "drops": [], "no_drop": False, "because": because}
        if not roster_full(roster, slots):
            act["no_drop"] = True
        else:
            ir = pick_ir(roster, slots, week, sched, now_ms) if allow_ir else None
            if ir: act["ir"] = ir
            else:
                act["drops"] = drop_candidates(roster, add, slots, week, final, sched, now_ms, protected_names, cfg)
                if not act["drops"]:
                    notes.append(f"{SLOTNAME.get(sl, sl)}: found {add['name']} but nobody is safe to drop (all starters/protected/locked)")
                    skipped.add(sl); continue
        actions.append(act)
        # simulate for the next iteration
        if act["ir"]: roster = [{**p, "slot": IR} if p["id"] == act["ir"]["id"] else p for p in roster]
        elif act["drops"]: roster = [p for p in roster if p["id"] != act["drops"][0]["p"]["id"]]
        roster.append({**add, "slot": BENCH})
    return {"deficits": first or {}, "actions": actions, "notes": notes}

# ---------------------------------------------------------------- the ONLY write path for add/drop ------------
class AutofillRefused(Exception):
    pass

def guard_autofill_payload(payload, team_id, roster, week, plan, locked, target_week=None):
    """Raise AutofillRefused unless payload is exactly part of the planned action `plan` ({"add": id, "drops": {ids},
    "ir": id|None, "no_drop": bool, "never_drop": {ids}}): one ADD (+<=1 planned DROP) for own team, or the one planned
    bench->IR move. Anything else (trades, extra items, other players, locked/IR/starter drops) is refused."""
    def no(why): raise AutofillRefused(f"AUTOFILL REFUSED: {why}")
    ok_keys = {"isLeagueManager", "teamId", "type", "scoringPeriodId", "executionType", "items", "bidAmount"}
    if not isinstance(payload, dict): no("payload not a dict")
    if set(payload) - ok_keys: no(f"unexpected keys {sorted(set(payload) - ok_keys)}")
    if payload.get("teamId") != team_id: no("teamId is not own team")
    if payload.get("isLeagueManager") not in (False, None): no("isLeagueManager must be False")
    if payload.get("executionType") != "EXECUTE": no("executionType must be EXECUTE")
    # `week` = the current scoring period. `target_week` is passed ONLY by the Tuesday look-ahead path and additionally
    # allows an ADD/DROP transaction stamped with that one upcoming period; nothing else is ever accepted.
    allowed_periods = {week} | ({target_week} if target_week is not None else set())
    if not isinstance(week, int) or payload.get("scoringPeriodId") not in allowed_periods: no("scoringPeriodId is not the current period (or the look-ahead target)")
    cur = {p["id"]: p for p in roster}; items = payload.get("items")
    if not isinstance(items, list) or not items: no("no items")
    typ = payload.get("type")
    if typ == "ROSTER":
        if plan.get("ir") is None or len(items) != 1: no("IR move not planned")
        if payload.get("scoringPeriodId") != week: no("IR moves are only allowed in the current period")
        it = items[0]
        if set(it) - {"playerId", "type", "fromLineupSlotId", "toLineupSlotId"}: no("unexpected IR item keys")
        pid = it.get("playerId")
        if it.get("type") != "LINEUP" or pid != plan["ir"]: no("IR item is not the planned player")
        if it.get("fromLineupSlotId") != BENCH or it.get("toLineupSlotId") != IR: no("IR move must be bench -> IR")
        if pid not in cur or cur[pid]["slot"] != BENCH or IR not in (cur[pid].get("elig") or []): no("player not an IR-eligible bench player")
        if pid in locked: no("player is locked")
        if "bidAmount" in payload: no("bidAmount on a roster move")
        return True
    if typ not in ("FREEAGENT", "WAIVER"): no(f"transaction type {typ!r} not allowed")
    if typ == "WAIVER" and payload.get("bidAmount") != 0: no("waiver claim must have bidAmount 0 (no FAAB)")
    if typ == "FREEAGENT" and "bidAmount" in payload: no("bidAmount on a free-agent add")
    adds = [i for i in items if i.get("type") == "ADD"]; drops = [i for i in items if i.get("type") == "DROP"]
    if len(adds) != 1 or len(drops) > 1 or len(adds) + len(drops) != len(items): no("must be exactly one ADD and at most one DROP")
    a = adds[0]
    if set(a) - {"playerId", "type", "toTeamId"} or a.get("toTeamId") != team_id or a.get("playerId") != plan["add"]: no("ADD is not the planned player to own team")
    if a["playerId"] in cur: no("added player is already on the roster")
    if drops:
        d = drops[0]; pid = d.get("playerId")
        if set(d) - {"playerId", "type", "fromTeamId"} or d.get("fromTeamId") != team_id: no("DROP malformed / not own team")
        if pid not in plan["drops"]: no("DROP is not a planned candidate")
        if pid in plan.get("never_drop", ()): no("DROP player is protected / starting / on IR")
        if pid not in cur or cur[pid]["slot"] != BENCH: no("DROP player is not on the bench")
        if pid in locked: no("DROP player is locked")
    elif not plan.get("no_drop"): no("roster is full: a planned DROP is required")
    return True

def post_tx(s, lid, payload, landed_check=None):
    r = post_espn(s, WRITES.format(g=GAME, s=SEASON, l=lid), payload, landed_check=landed_check)
    try:
        b = r.json()
        body = json.dumps({k: b.get(k) for k in ("id", "type", "status", "isPending", "processDate", "messages") if k in b}) if r.status_code < 300 \
            else json.dumps(b.get("messages") or b)[:400]
    except Exception:
        body = r.text[:300]
    return r.status_code, body

# ---------------------------------------------------------------- state ---------------------------------------
def load_state():
    try: st = json.loads(STATE.read_text())
    except Exception: st = {}
    st.setdefault("moves", {}); st.setdefault("pending", []); return st

def save_state(st, cur_week=None):
    if cur_week is not None:
        st["moves"] = {k: v for k, v in st["moves"].items() if int(k.split("|")[1]) >= cur_week - 2}
    REPORTS.mkdir(parents=True, exist_ok=True); STATE.write_text(json.dumps(st, indent=1))

# ---------------------------------------------------------------- live helpers --------------------------------
def enrich(p, week, final, sched):
    p["next"] = eff_proj(p, week, sched); return p

def desc(p): return f"{p['name']} ({p['pos']})"

def build_payloads(L, week, act, drop):
    T = L["teamId"]; items = [{"playerId": act["add"]["id"], "type": "ADD", "toTeamId": T}]
    if drop: items.append({"playerId": drop["p"]["id"], "type": "DROP", "fromTeamId": T})
    pl = {"isLeagueManager": False, "teamId": T, "type": "FREEAGENT" if act["kind"] == "FA" else "WAIVER",
          "scoringPeriodId": week, "executionType": "EXECUTE", "items": items}
    if act["kind"] != "FA": pl["bidAmount"] = 0
    return pl

def plan_meta(act, roster, slots, desired_after):
    never = {p["id"] for p in roster if p["slot"] == IR} | {pid for pid, sl in desired_after.items() if sl != BENCH}
    return {"add": act["add"]["id"], "drops": {d["p"]["id"] for d in act["drops"]}, "ir": act["ir"]["id"] if act["ir"] else None,
            "no_drop": act["no_drop"] or bool(act["ir"]), "never_drop": never}

def execute_action(s, L, week, final, sched, act, roster, slots, cfg, protected_names, now_ms, days, state, lines, tx_week=None):
    """Run one planned action through the autofill guard. Returns (ok, summary)."""
    lid, T = L["leagueId"], L["teamId"]
    tx = tx_week if tx_week is not None else week          # period stamped on transactions (current period)
    tgt = week if week != tx else None                      # look-ahead target, only when it differs from the current period
    sim = roster + [{**act["add"], "slot": BENCH}]
    desired_after, _, locked, _ = analyse_lineup(sim, slots, week, sched, now_ms)
    locked = locked | {p["id"] for p in roster if p.get("txLocked")}
    meta = plan_meta(act, roster, slots, desired_after)
    why_drop = None
    if act["ir"]:
        ip = act["ir"]
        pl = {"isLeagueManager": False, "teamId": T, "type": "ROSTER", "scoringPeriodId": tx, "executionType": "EXECUTE",
              "items": [{"playerId": ip["id"], "type": "LINEUP", "fromLineupSlotId": BENCH, "toLineupSlotId": IR}]}
        guard_autofill_payload(pl, T, roster, tx, meta, locked, tgt)
        def _ir_landed(pid=ip["id"]):
            _, ros2 = team_roster(s, lid, T, week, refresh=True)
            return {p["id"]: p for p in ros2}.get(pid, {}).get("slot") == IR
        code, body = post_tx(s, lid, pl, landed_check=_ir_landed); lines.append(f"  IR move {ip['name']}: POST {code} {body}")
        time.sleep(2)
        _, ros2 = team_roster(s, lid, T, week)
        if {p["id"]: p for p in ros2}.get(ip["id"], {}).get("slot") != IR:
            return False, f"IR move for {ip['name']} did not take (ESPN {code}); nothing added"
        why_drop = f"moved {ip['name']} to IR instead of dropping anyone"
    attempts = ([None] if (act["ir"] or act["no_drop"]) else act["drops"][:3])
    kind, last = act["kind"], ""
    for drop in attempts:
        a = {**act, "kind": kind}
        pl = build_payloads(L, tx, a, drop)
        guard_autofill_payload(pl, T, roster if not act["ir"] else [{**p, "slot": IR} if p["id"] == act["ir"]["id"] else p for p in roster],
                               tx, meta, locked, tgt)
        def _add_landed(add_id=act["add"]["id"], typ=pl["type"]):
            _, ros2 = team_roster(s, lid, T, week, refresh=True)
            if add_id in {p["id"] for p in ros2}:
                return True
            if typ != "FREEAGENT":
                j = league(s, lid, ["mTransactions2"])
                for txr in j.get("transactions") or []:
                    if txr.get("teamId") == T and txr.get("status") in ("PENDING", "EXECUTED", "SUCCESS"):
                        if any(i.get("type") == "ADD" and i.get("playerId") == add_id for i in txr.get("items") or []):
                            return True
            return False
        code, body = post_tx(s, lid, pl, landed_check=_add_landed); last = f"{pl['type']} {code} {body}"
        lines.append(f"  {desc(act['add'])}" + (f" / drop {drop['p']['name']}" if drop else "") + f": {last}")
        if code in (200, 201):
            time.sleep(2); _, ros2 = team_roster(s, lid, T, week); ids = {p["id"] for p in ros2}
            if kind == "FA":
                if act["add"]["id"] not in ids: return False, f"ESPN accepted but {act['add']['name']} is not on the roster yet ({body[:80]})"
                return True, f"added {desc(act['add'])} proj {act['add']['next']:.1f}" + (f", dropped {desc(drop['p'])} ({drop['why']}, {drop['p'].get('own') or 0:.0f}% owned)" if drop else "") + (f"; {why_drop}" if why_drop else "")
            state["pending"].append({"lid": lid, "tid": T, "week": week, "add": act["add"]["id"], "add_name": act["add"]["name"],
                                     "drop": drop["p"]["id"] if drop else None, "league": L["league"], "team": L["team"], "ts": int(time.time())})
            return True, f"waiver claim placed for {desc(act['add'])}" + (f", dropping {desc(drop['p'])} if it clears" if drop else "") + " (lineup is set after it processes)"
        if kind == "FA" and code == 409 and "free agent" in body.lower() and claim_in_time(act["add"], week, sched, now_ms, days, cfg):
            kind = "WAIVER"
            a = {**act, "kind": kind}; pl = build_payloads(L, tx, a, drop)
            guard_autofill_payload(pl, T, roster, tx, meta, locked, tgt)
            def _claim_landed(add_id=act["add"]["id"]):
                _, ros2 = team_roster(s, lid, T, week, refresh=True)
                if add_id in {p["id"] for p in ros2}:
                    return True
                j = league(s, lid, ["mTransactions2"])
                for txr in j.get("transactions") or []:
                    if txr.get("teamId") == T and txr.get("status") in ("PENDING", "EXECUTED", "SUCCESS"):
                        if any(i.get("type") == "ADD" and i.get("playerId") == add_id for i in txr.get("items") or []):
                            return True
                return False
            code, body = post_tx(s, lid, pl, landed_check=_claim_landed); last = f"WAIVER(fallback) {code} {body}"; lines.append(f"  {last}")
            if code in (200, 201):
                state["pending"].append({"lid": lid, "tid": T, "week": week, "add": act["add"]["id"], "add_name": act["add"]["name"],
                                         "drop": drop["p"]["id"] if drop else None, "league": L["league"], "team": L["team"], "ts": int(time.time())})
                return True, f"waiver claim placed for {desc(act['add'])} (not a free agent right now)"
        if not (drop and ("drop" in body.lower())): break   # only retry the next drop when ESPN objected to the drop
    return False, f"ESPN rejected the move for {desc(act['add'])}: {last[:160]}"

def settle(s):
    """Check pending autofill claims. Prints NEEDS_LINEUP=1 when one landed. Pushes on landed/failed."""
    st = load_state(); keep, landed, msgs = [], False, []
    cfg = {(L["leagueId"]): L for L in load_leagues()["leagues"]}
    for pnd in st["pending"]:
        L = cfg.get(pnd["lid"])
        if not L: continue
        cur = league(s, L["leagueId"], ["mStatus"])["status"]["latestScoringPeriod"]
        _, ros = team_roster(s, L["leagueId"], L["teamId"], cur)
        if any(p["id"] == pnd["add"] for p in ros):
            landed = True; msgs.append(f"{L['team']}: claim for {pnd['add_name']} went through"); log(f"settle: landed {pnd['add_name']}"); continue
        j = league(s, L["leagueId"], ["mTransactions2"])
        mine = [t for t in j.get("transactions", []) if t.get("teamId") == L["teamId"] and t.get("type") == "WAIVER"
                and any(i["type"] == "ADD" and i["playerId"] == pnd["add"] for i in t.get("items", []))]
        mine.sort(key=lambda t: t.get("proposedDate") or 0)
        status = mine[-1].get("status") if mine else "UNKNOWN"
        if status == "PENDING" and pnd["week"] == cur: keep.append(pnd); continue
        if status.startswith("FAILED") or status == "CANCELED" or pnd["week"] != cur or status == "UNKNOWN":
            key = f"{pnd['lid']}|{pnd['week']}"; st["moves"][key] = max(0, st["moves"].get(key, 1) - 1)
            msgs.append(f"{L['team']}: autofill claim for {pnd['add_name']} did not go through ({status.replace('FAILED_', '').lower()})")
            log(f"settle: failed {pnd['add_name']} {status}")
        else: keep.append(pnd)
    st["pending"] = keep; save_state(st)
    if msgs: log("push: " + str(notify("Fantasy football autofill", " | ".join(msgs)[:900])))
    print("NEEDS_LINEUP=" + ("1" if landed else "0"))

# ---------------------------------------------------------------- main ----------------------------------------
def fmt_plan(P, week):
    out = []
    for a in P["actions"]:
        d = a["drops"][0] if a["drops"] else None
        line = (f"  {SLOTNAME.get(a['slot'], a['slot'])} empty because " + "; ".join(a.get("because") or ["no eligible player"]) + "\n") + f"  ADD {desc(a['add'])} [{a['kind']}] proj {a['add']['next']:.1f} wk{week}, {a['add'].get('own') or 0:.0f}% owned for {SLOTNAME.get(a['slot'], a['slot'])}"
        if a["ir"]: line += f" | first move {a['ir']['name']} to IR (open slot)"
        elif d: line += f" | DROP {desc(d['p'])} ({d['why']}, value {d['value']}, {d['p'].get('own') or 0:.0f}% owned)"
        else: line += " | open roster spot, no drop needed"
        out.append(line)
        for alt in a["drops"][1:3]: out.append(f"    alt drop: {desc(alt['p'])} value {alt['value']}")
    return out

def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "plan"
    if mode not in ("plan", "run", "settle"): sys.exit(__doc__)
    ensure_dirs(); cfg = get_cfg()
    if not cfg["enabled"] and mode != "plan":   # `plan` is a dry run, so it works before you turn the feature on
        print('autofill is disabled (set "autofill": {"enabled": true} in config.json to use it)')
        if mode == "settle": print("NEEDS_LINEUP=0")
        return
    raw = load_leagues()
    s = session()
    if mode == "settle": return settle(s)
    week_arg = int(sys.argv[sys.argv.index("--week") + 1]) if "--week" in sys.argv else None
    lookahead = "--lookahead" in sys.argv                    # Tuesday look-ahead: target the UPCOMING week's lineup
    tag = ("lookahead-" if lookahead else "") + mode
    sched = pro_schedule(s); st = load_state(); report = {"mode": tag, "time": now_str(), "teams": []}
    now_ms = int(time.time() * 1000)
    prune_week = None
    for L in raw["leagues"]:
        lines = []; entry = {"league": L["league"], "team": L["team"]}
        try:
            stat = league(s, L["leagueId"], ["mStatus"])["status"]; current, final = stat["latestScoringPeriod"], stat["finalScoringPeriod"]
            prune_week = current
            # upcoming week = the one whose lineup is next: normally ESPN has already rolled `current` over by Tuesday 8 AM
            # (upcoming == current); if it has not, it is current + 1. Transactions are always stamped with `current`.
            upcoming = upcoming_week(current, final, week_started(sched, current))
            week = week_arg or (upcoming if lookahead else current)
            live = (mode == "run" and not week_arg and week == (upcoming if lookahead else current))
            j, ros = team_roster(s, L["leagueId"], L["teamId"], week)
            if week != current:    # players locked in the still-current period can't be dropped yet: never choose them
                _, now_ros = team_roster(s, L["leagueId"], L["teamId"], current)
                tl = {p["id"] for p in now_ros if p["lineupLocked"]}
                for p in ros: p["txLocked"] = p["id"] in tl
            slots = j["settings"]["rosterSettings"]["lineupSlotCounts"]
            days = (j["settings"].get("acquisitionSettings") or {}).get("waiverProcessDays")
            key = move_key(L["leagueId"], week); used = st["moves"].get(key, 0)
            prot = protected_for(cfg, L["leagueId"])
            log(f"== {now_str()} autofill {tag} | {L['league']} / {L['team']} | week {week} (current {current}) | moves used {used}/{cfg['max_moves_per_team_week']}")
            if any(p["lid"] == L["leagueId"] and p["week"] == week for p in st["pending"]) and not week_arg:
                log("  a waiver claim from autofill is still pending for this week; waiting for it"); entry["status"] = "pending"; report["teams"].append(entry); continue
            for p in ros: enrich(p, week, final, sched)
            movable = [p for p in ros if p["slot"] != IR]
            for p in movable:
                p["ros"] = round(ros_value(p, week, final, sched), 1)
            cache = {}
            def fas_for(slot):
                if slot not in cache:
                    cache[slot] = [enrich(p, week, final, sched) for p in free_agents(s, L["leagueId"], week, [slot])]
                return cache[slot]
            P = plan_team(ros, slots, week, final, sched, fas_for, cfg, now_ms, used, prot, days, allow_ir=(week == current))
            desired, deficits, locked, w = analyse_lineup(ros, slots, week, sched, now_ms)
            starters = ", ".join(f"{SLOTNAME[desired[p['id']]]}:{p['name']}{'' if avail(p, week, sched) else '(NO GAME/OUT)'}" for p in sorted(movable, key=lambda p: desired[p["id"]]) if desired[p["id"]] != BENCH)
            lines.append(f"  lineup: {starters}")
            lines.append("  missing slots: " + (", ".join(f"{n} {SLOTNAME.get(sl, sl)}" for sl, n in P["deficits"].items()) or "none - nothing to do"))
            lines += fmt_plan(P, week)
            for n in P["notes"]: lines.append(f"  note: {n}")
            entry.update({"week": week, "missing": {SLOTNAME.get(k, k): v for k, v in P["deficits"].items()}, "notes": P["notes"],
                          "planned": [{"add": a["add"]["name"], "kind": a["kind"], "drop": a["drops"][0]["p"]["name"] if a["drops"] else None,
                                       "ir": a["ir"]["name"] if a["ir"] else None} for a in P["actions"]]})
            pushes = []
            if live and P["actions"]:
                ok_n = 0
                for a in P["actions"]:
                    ok, summary = execute_action(s, L, week, final, sched, a, ros, slots, cfg, prot, now_ms, days, st, lines, tx_week=current)
                    lines.append(f"  RESULT {'OK' if ok else 'FAIL'}: {summary}")
                    pushes.append(("" if ok else "FAILED: ") + f"{SLOTNAME.get(a['slot'], a['slot'])} {'will be' if lookahead else 'was'} empty"
                                  + (f" ({'; '.join(a['because'])})" if a.get("because") else "") + " - " + summary)
                    if ok: ok_n += 1; st["moves"][key] = st["moves"].get(key, 0) + 1; save_state(st, current)
                    else: break
                    time.sleep(2); _, ros = team_roster(s, L["leagueId"], L["teamId"], week)
                    for p in ros: enrich(p, week, final, sched); p["ros"] = round(ros_value(p, week, final, sched), 1)
                    if week != current:
                        _, now_ros = team_roster(s, L["leagueId"], L["teamId"], current); tl = {p["id"] for p in now_ros if p["lineupLocked"]}
                        for p in ros: p["txLocked"] = p["id"] in tl
                entry["status"] = "ok" if ok_n == len(P["actions"]) else "fail"
            else:
                entry["status"] = "planned" if P["actions"] else ("none" if not P["notes"] else "stuck")
            if live and P["notes"] and not P["actions"]: pushes.append("could not fix an empty slot: " + "; ".join(P["notes"])[:300])
            elif live and P["notes"]: pushes.append("note: " + "; ".join(P["notes"])[:200])
            if pushes and live:
                log("  push: " + str(notify(f"Autofill: {L['team']}", f"wk{week}{' look-ahead' if lookahead else ''}: " + " | ".join(pushes)[:900])))
        except AutofillRefused as e:
            lines.append(f"  {e}"); entry["status"] = "refused"
            if mode == "run": notify("Fantasy football autofill", f"{L['team']}: autofill guard refused a move; nothing sent. {str(e)[:150]}")
        except SystemExit:
            raise
        except Exception as e:
            lines.append(f"  EXCEPTION {type(e).__name__}: {str(e)[:200]}"); entry["status"] = "fail"; entry["err"] = str(e)[:200]
            if mode == "run": notify("Fantasy football autofill", f"{L['team']}: autofill check failed ({str(e)[:120]}). No move made unless listed earlier.")
        for ln in lines: log(ln)
        report["teams"].append(entry)
    save_state(st, prune_week)
    (REPORTS / f"autofill_{tag}_latest.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    log("DONE autofill " + tag + " " + " ".join(f"{t.get('status')}" for t in report["teams"]))

if __name__ == "__main__":
    main()
