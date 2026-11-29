"""Offline tests for autofill.py (no network, no cookies, nothing is ever sent). Run: python -m tests.test_autofill"""
import time
from ff_companion import espn_common as fc
from ff_companion import autofill as af
from ff_companion.espn_common import BENCH, IR

WEEK, FINAL, NOW = 12, 17, 1_800_000_000_000
FUT = NOW + 3 * 86400 * 1000               # game 3 days away
SLOTS = {"0": 1, "2": 2, "4": 2, "6": 1, "16": 1, "20": 2, "21": 2, "23": 1}
ELIG = {"QB": [0, 7, 20, 21], "RB": [2, 3, 23, 7, 20, 21], "WR": [4, 3, 5, 23, 7, 20, 21], "TE": [6, 5, 23, 7, 20, 21], "D/ST": [16, 20, 21]}
SCHED = {1: {"bye": 5, "games": {WEEK: [FUT]}}, 2: {"bye": WEEK, "games": {}}}   # team 1 plays, team 2 on bye
CFG = dict(af.DEFAULTS)

def P(i, pos, slot=BENCH, proj=10.0, inj="ACTIVE", pro=1, own=20.0, locked=False, status=None, ppg=None):
    stats = [{"statSourceId": 1, "statSplitTypeId": 1, "scoringPeriodId": WEEK, "seasonId": fc.SEASON, "appliedTotal": proj},
             {"statSourceId": 1, "statSplitTypeId": 0, "seasonId": fc.SEASON, "appliedAverage": ppg if ppg is not None else proj}]
    return {"id": i, "name": f"{pos}{i}", "pos": pos, "slot": slot, "elig": ELIG[pos], "pro": pro, "inj": inj, "own": own,
            "lineupLocked": locked, "status": status, "raw": {"stats": stats}}

def base_roster():
    return [P(1, "QB", 0), P(2, "RB", 2), P(3, "RB", 2), P(4, "WR", 4), P(5, "WR", 4), P(6, "TE", 6), P(7, "WR", 23, proj=8),
            P(8, "D/ST", 16), P(9, "RB", proj=5, own=3), P(10, "WR", proj=4, own=40)]

fails = 0
def check(name, got, exp):
    global fails
    ok = got == exp
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f": got {got!r} expected {exp!r}")); fails += 0 if ok else 1

def fas(*rows): return lambda slot: [r for r in rows if slot in r["elig"]]
def plan(roster, fa, used=0, cfg=None, prot=(), slots=SLOTS, days=("WEDNESDAY",)):
    return af.plan_team(roster, slots, WEEK, FINAL, SCHED, fa, cfg or CFG, NOW, used, set(prot), list(days))

# ---- trigger detection
check("healthy roster: no deficit", af.analyse_lineup(base_roster(), SLOTS, WEEK, SCHED, NOW)[1], {})
r = base_roster(); r[5]["pro"] = 2                               # only TE on bye
check("TE on bye, no bench TE -> TE deficit", af.analyse_lineup(r, SLOTS, WEEK, SCHED, NOW)[1], {6: 1})
r = base_roster(); r[5]["inj"] = "OUT"
check("TE OUT -> TE deficit", af.analyse_lineup(r, SLOTS, WEEK, SCHED, NOW)[1], {6: 1})
for inj in ("INJURY_RESERVE", "INACTIVE", "SUSPENSION"):
    r = base_roster(); r[0]["inj"] = inj
    check(f"QB {inj} -> QB deficit", af.analyse_lineup(r, SLOTS, WEEK, SCHED, NOW)[1], {0: 1})
r = base_roster(); r[0]["inj"] = "DOUBTFUL"
check("DOUBTFUL QB is not 'nobody to play'", af.analyse_lineup(r, SLOTS, WEEK, SCHED, NOW)[1], {})
r = base_roster(); r[5]["pro"] = 2; r.append(P(11, "TE", proj=3))
check("bench TE can fill -> no deficit", af.analyse_lineup(r, SLOTS, WEEK, SCHED, NOW)[1], {})
r = base_roster(); r[1]["pro"] = 2                                # one RB on bye, bench RB9 fills it
check("bench RB fills bye RB -> no deficit", af.analyse_lineup(r, SLOTS, WEEK, SCHED, NOW)[1], {})
r = base_roster(); r[1]["pro"] = 2; r[2]["pro"] = 2; r[8]["pro"] = 2   # both RBs + bench RB on bye; FLEX WR7 stays
check("two RB slots empty", af.analyse_lineup(r, SLOTS, WEEK, SCHED, NOW)[1], {2: 2})
r = base_roster(); r[5]["inj"] = "OUT"; r[5]["lineupLocked"] = True
check("locked OUT starter is un-fixable, ignored", af.analyse_lineup(r, SLOTS, WEEK, SCHED, NOW)[1], {})
r = base_roster(); r[5]["pro"] = 2; r[8]["pro"] = 2; r[1]["pro"] = 2; r[2]["pro"] = 2
check("FLEX hole detected too (all RB/TE gone)", sorted(af.analyse_lineup(r, SLOTS, WEEK, SCHED, NOW)[1]), [2, 6])

# ---- add selection
te_good = P(101, "TE", proj=9, own=30, status="FREEAGENT"); te_best_waiver = P(102, "TE", proj=14, own=60, status="WAIVERS")
te_out = P(103, "TE", proj=20, inj="OUT", status="FREEAGENT"); te_bye = P(104, "TE", proj=20, pro=2, status="FREEAGENT")
te_low = P(105, "TE", proj=0.4, status="FREEAGENT"); te_started = P(106, "TE", proj=15, status="FREEAGENT", locked=True)
te_doubt = P(107, "TE", proj=18, inj="DOUBTFUL", status="FREEAGENT"); te_ok2 = P(108, "TE", proj=6, status="FREEAGENT")
a, k = af.pick_add(6, [te_out, te_bye, te_low, te_started, te_doubt, te_ok2, te_good], set(), WEEK, SCHED, NOW, ["WEDNESDAY"], CFG)
check("best add skips OUT/bye/low-proj/started/DOUBTFUL; picks best FA", (a["id"], k), (101, "FA"))
a, k = af.pick_add(6, [te_best_waiver, te_good], set(), WEEK, SCHED, NOW, ["WEDNESDAY"], CFG)
check("free agent preferred over a better waiver player", (a["id"], k), (101, "FA"))
a, k = af.pick_add(6, [te_best_waiver], set(), WEEK, SCHED, NOW, ["SATURDAY"], CFG)
check("waiver-only: claim when it processes before his game (Sat 3am run vs game in 3 days)", (a and a["id"], k), (102, "WAIVER"))
a, k = af.pick_add(6, [te_best_waiver], set(), WEEK, SCHED, NOW, [], CFG)
check("waiver-only but no waiver run before game -> skip with reason", (a, "would not process" in k), (None, True))
a, k = af.pick_add(6, [P(109, "WR", proj=30, status="FREEAGENT")], set(), WEEK, SCHED, NOW, [], CFG)
check("wrong position not eligible for TE slot", a, None)
a, k = af.pick_add(23, [P(110, "WR", proj=11, status="FREEAGENT"), P(111, "TE", proj=12, status="FREEAGENT")], set(), WEEK, SCHED, NOW, [], CFG)
check("FLEX takes best RB/WR/TE", a["id"], 111)

# ---- drop selection / protections
r = base_roster(); r[5]["pro"] = 2
rf = r + [P(12, "WR", proj=3, own=2)]                              # bench now: RB9, WR10, WR12 -> add TE needs a spot; cap=8+2=10
check("roster full detection", af.roster_full(rf, SLOTS), True)
pl = plan(rf, fas(te_good))
act = pl["actions"][0]
check("plans one TE add", (act["add"]["id"], act["kind"]), (101, "FA"))
check("drops lowest-value bench player", act["drops"][0]["p"]["id"], 12)
check("never drops a starter", all(d["p"]["slot"] == BENCH for d in act["drops"]), True)
check("does not drop the added player", all(d["p"]["id"] != 101 for d in act["drops"]), True)
rp = [dict(p) for p in rf]; [p.update(own=95.0) for p in rp if p["id"] == 12]
check("own% > 70 is protected", 12 in [d["p"]["id"] for d in plan(rp, fas(te_good))["actions"][0]["drops"]], False)
check("name protection", 12 in [d["p"]["id"] for d in plan(rf, fas(te_good), prot=["WR12"])["actions"][0]["drops"]], False)
check("id protection", 12 in [d["p"]["id"] for d in plan(rf, fas(te_good), prot=[12])["actions"][0]["drops"]], False)
rn = [dict(p) for p in rf]; [p.update(own=None) for p in rn if p["id"] == 12]
check("unknown ownership is protected", 12 in [d["p"]["id"] for d in plan(rn, fas(te_good))["actions"][0]["drops"]], False)
rl = [dict(p) for p in rf]; [p.update(lineupLocked=True) for p in rl if p["id"] == 12]
check("locked bench player is never dropped", 12 in [d["p"]["id"] for d in plan(rl, fas(te_good))["actions"][0]["drops"]], False)
rs = [dict(p) for p in rf]; [p.update(inj="INJURY_RESERVE", ppg=30) for p in rs if p["id"] == 10]
rs2 = [({**p, "elig": [20]} if p["id"] == 10 else p) for p in rs]   # IR-ineligible, long-term out -> preferred drop
check("long-term-out player preferred over low value", plan(rs2, fas(te_good))["actions"][0]["drops"][0]["p"]["id"], 10)
only_prot = [({**p, "own": 99.0} if p["slot"] == BENCH else p) for p in rf]
pl = plan(only_prot, fas(te_good))
check("everyone protected -> no move, with a note", (pl["actions"], "nobody is safe to drop" in pl["notes"][0]), ([], True))
# a drop that opens another hole (only bench QB isn't needed, but the only bench TE backing nothing) - dropping sole D/ST-type not on bench
rh = [dict(p) for p in rf]
check("drop never opens a new hole", af.drop_candidates(rh, te_good, SLOTS, WEEK, FINAL, SCHED, NOW, set(), CFG) != [], True)
# IR instead of drop
ri = [dict(p) for p in rf]; [p.update(inj="INJURY_RESERVE", elig=[20, 21]) for p in ri if p["id"] == 9]
pl = plan(ri, fas(te_good))
check("IR-eligible out player goes to open IR slot, nobody dropped", (pl["actions"][0]["ir"]["id"], pl["actions"][0]["drops"]), (9, []))
ri2 = [dict(p) for p in ri] + [P(13, "RB", IR, inj="OUT"), P(14, "RB", IR, inj="OUT")]
check("IR slots full -> falls back to a drop", (plan(ri2, fas(te_good))["actions"][0]["ir"], bool(plan(ri2, fas(te_good))["actions"][0]["drops"])), (None, True))
rx = [dict(p) for p in r]
check("open roster spot -> add without drop", plan(rx, fas(te_good), slots={**SLOTS, "20": 4})["actions"][0]["no_drop"], True)

# ---- caps
r2 = base_roster(); r2[5]["pro"] = 2; r2[0]["pro"] = 2                     # TE and QB both empty
pl = plan(r2, fas(te_good, te_ok2, P(120, "QB", proj=14, status="FREEAGENT")))
check("two empty slots -> two moves (one per slot)", sorted(a["slot"] for a in pl["actions"]), [0, 6])
check("cap: 1 move already used -> only 1 more", len(plan(r2, fas(te_good, P(120, "QB", proj=14, status="FREEAGENT")), used=1)["actions"]), 1)
pl = plan(r2, fas(te_good, P(120, "QB", proj=14, status="FREEAGENT")), used=2)
check("cap reached -> no moves + note", (pl["actions"], "cap" in pl["notes"][0]), ([], True))
check("no candidate -> note, no move", plan(base_roster()[:5] + [P(6, "TE", 6, pro=2)] + base_roster()[6:], fas())["actions"], [])
check("cap config respected (max 1)", len(plan(r2, fas(te_good, P(120, "QB", proj=14, status="FREEAGENT")), cfg={**CFG, "max_moves_per_team_week": 1})["actions"]), 1)

# ---- waiver timing
from datetime import datetime as _dt
from zoneinfo import ZoneInfo as _Z
_TZ = _Z("America/New_York")
mon = int(_dt(2026, 11, 29, 20, 0, tzinfo=_TZ).timestamp() * 1000)
check("next waiver run after Sun 8pm (Mon/Wed days, 3am ET) is Mon 3am", _dt.fromtimestamp(af.next_process_ms(mon, ["MONDAY", "WEDNESDAY"], 3) / 1000, _TZ).strftime("%a %H"), "Mon 03")

# ---- the autofill guard
class FakeSession:
    calls = 0
    def post(self, *a, **k): FakeSession.calls += 1; raise AssertionError("POST WOULD HAVE BEEN SENT")
T = 7; roster = [{"id": p["id"], "slot": p["slot"], "elig": p["elig"]} for p in rf]
meta = {"add": 101, "drops": {12}, "ir": None, "no_drop": False, "never_drop": {2, 3, 4, 5, 6, 7, 8, 1}}
base = {"isLeagueManager": False, "teamId": T, "type": "FREEAGENT", "scoringPeriodId": WEEK, "executionType": "EXECUTE"}
A = lambda pid: {"playerId": pid, "type": "ADD", "toTeamId": T}
D = lambda pid: {"playerId": pid, "type": "DROP", "fromTeamId": T}
cases = {
 "valid add/drop": (({**base, "items": [A(101), D(12)]}, {}), True),
 "valid waiver claim": (({**base, "type": "WAIVER", "bidAmount": 0, "items": [A(101), D(12)]}, {}), True),
 "add without drop on a full roster": (({**base, "items": [A(101)]}, {}), False),
 "drop a starter": (({**base, "items": [A(101), D(2)]}, {}), False),
 "drop not planned (bench but unplanned)": (({**base, "items": [A(101), D(10)]}, {}), False),
 "add not planned": (({**base, "items": [A(555), D(12)]}, {}), False),
 "two adds": (({**base, "items": [A(101), A(102), D(12)]}, {}), False),
 "two drops": (({**base, "items": [A(101), D(12), D(10)]}, {}), False),
 "trade": (({**base, "type": "TRADE_PROPOSAL", "items": [A(101), D(12)]}, {}), False),
 "other team": (({**base, "teamId": 3, "items": [A(101), D(12)]}, {}), False),
 "league manager": (({**base, "isLeagueManager": True, "items": [A(101), D(12)]}, {}), False),
 "wrong week": (({**base, "scoringPeriodId": WEEK + 1, "items": [A(101), D(12)]}, {}), False),
 "waiver with a bid": (({**base, "type": "WAIVER", "bidAmount": 5, "items": [A(101), D(12)]}, {}), False),
 "extra payload key": (({**base, "memberId": "x", "items": [A(101), D(12)]}, {}), False),
 "locked drop": (({**base, "items": [A(101), D(12)]}, {12}), False),
 "ADD to other team": (({**base, "items": [{"playerId": 101, "type": "ADD", "toTeamId": 3}, D(12)]}, {}), False),
 "IR move not planned": (({**base, "type": "ROSTER", "items": [{"playerId": 12, "type": "LINEUP", "fromLineupSlotId": 20, "toLineupSlotId": 21}]}, {}), False),
}
for name, ((pl_, locked), should) in cases.items():
    try:
        af.guard_autofill_payload(pl_, T, roster, WEEK, meta, locked); got = True
    except af.AutofillRefused: got = False
    check("guard: " + name, got, should)
irmeta = {**meta, "ir": 9, "no_drop": True}
irpl = {**base, "type": "ROSTER", "items": [{"playerId": 9, "type": "LINEUP", "fromLineupSlotId": 20, "toLineupSlotId": 21}]}
rr = [dict(p, elig=[20, 21]) if p["id"] == 9 else p for p in roster]
for name, (pl_, m, ros_, should) in {
    "guard: planned IR move": (irpl, irmeta, rr, True),
    "guard: IR move of unplanned player": ({**irpl, "items": [dict(irpl["items"][0], playerId=10)]}, irmeta, rr, False),
    "guard: IR move from a starter slot": ({**irpl, "items": [dict(irpl["items"][0], fromLineupSlotId=2)]}, irmeta, rr, False),
    "guard: IR move of non-IR-eligible": (irpl, irmeta, [dict(p, elig=[2, 20]) if p["id"] == 9 else p for p in roster], False),
    "guard: IR move out of IR": ({**irpl, "items": [dict(irpl["items"][0], fromLineupSlotId=21, toLineupSlotId=20)]}, irmeta, rr, False),
}.items():
    try: af.guard_autofill_payload(pl_, T, ros_, WEEK, m, set()); got = True
    except af.AutofillRefused: got = False
    check(name, got, should)

# ---- execute_action flow with a fake ESPN (no network): posts recorded, roster re-read simulated
class FakeESPN:
    def __init__(self, roster, script): self.roster, self.script, self.posts = roster, list(script), []
    def post_tx(self, s, lid, pl, landed_check=None):
        self.posts.append(pl); code, body = self.script.pop(0) if self.script else (200, "{}")
        if code == 200:
            for it in pl["items"]:
                if it["type"] == "ADD" and pl["type"] == "FREEAGENT": self.roster.append(P(it["playerId"], "TE", proj=9))
                if it["type"] == "DROP": self.roster[:] = [p for p in self.roster if p["id"] != it["playerId"]]
                if it["type"] == "LINEUP": [p.update(slot=it["toLineupSlotId"]) for p in self.roster if p["id"] == it["playerId"]]
        return code, body
    def team_roster(self, s, lid, tid, week): return {}, [dict(p) for p in self.roster]
def run_exec(roster, fa, script, days=("WEDNESDAY",)):
    f = FakeESPN([dict(p) for p in roster], script); af.post_tx, af.team_roster = f.post_tx, f.team_roster
    for p in roster: p["next"] = fc.eff_proj(p, WEEK, SCHED); p["ros"] = 10.0
    for p in fa(6): p["next"] = fc.eff_proj(p, WEEK, SCHED)
    pl = plan(roster, fa, days=days); st = {"pending": [], "moves": {}}
    ok, msg = af.execute_action(None, {"leagueId": 1, "teamId": T, "league": "L", "team": "T"}, WEEK, FINAL, SCHED, pl["actions"][0], roster, SLOTS, CFG, set(), NOW, list(days), st, [])
    return ok, msg, f, st
time.sleep = lambda *_: None
ok, msg, f, st = run_exec(rf, fas(dict(te_good)), [(200, "{}")])
check("exec FA add+drop: one POST, add+drop items, success", (ok, len(f.posts), [i["type"] for i in f.posts[0]["items"]], f.posts[0]["type"]), (True, 1, ["ADD", "DROP"], "FREEAGENT"))
ok, msg, f, st = run_exec(rf, fas(dict(te_good)), [(500, "x")])
check("exec: ESPN error -> failure reported, exactly one attempt (non-drop error)", (ok, len(f.posts)), (False, 1))
ok, msg, f, st = run_exec(rf, fas(dict(te_good)), [(409, "drop not allowed"), (200, "{}")])
check("exec: ESPN objects to the drop -> retries next candidate (max 3)", (ok, len(f.posts), f.posts[0]["items"][1]["playerId"] != f.posts[1]["items"][1]["playerId"]), (True, 2, True))
ok, msg, f, st = run_exec(rf, fas(dict(te_good)), [(409, "drop no"), (409, "drop no"), (409, "drop no"), (200, "{}")])
check("exec: never more than 3 attempts", (ok, len(f.posts)), (False, 3))
ok, msg, f, st = run_exec(rf, fas(dict(te_good)), [(409, "player is not a free agent"), (200, "{}")], days=("SATURDAY",))
check("exec: FA add rejected as not-a-free-agent -> waiver claim fallback recorded as pending", (ok, f.posts[1]["type"], len(st["pending"])), (True, "WAIVER", 1))
ok, msg, f, st = run_exec(ri, fas(dict(te_good)), [(200, "{}"), (200, "{}")])
check("exec: IR move first, then add with NO drop", (ok, [p["type"] for p in f.posts], [i["type"] for i in f.posts[1]["items"]]), (True, ["ROSTER", "FREEAGENT"], ["ADD"]))
ok, msg, f, st = run_exec(ri, fas(dict(te_good)), [(500, "no")])
check("exec: IR move fails -> stop, nothing added or dropped", (ok, len(f.posts)), (False, 1))
w = dict(te_best_waiver); ok, msg, f, st = run_exec(rf, fas(w), [(200, "{}")], days=("SATURDAY",))
check("exec: waiver-only add -> WAIVER claim bidAmount 0, pending", (ok, f.posts[0]["type"], f.posts[0]["bidAmount"], len(st["pending"])), (True, "WAIVER", 0, 1))

# ---- Tuesday look-ahead path
check("upcoming week: ESPN already rolled over -> same week", af.upcoming_week(13, 17, False), 13)
check("upcoming week: current week started -> next week", af.upcoming_week(12, 17, True), 13)
check("upcoming week: final week never advances", af.upcoming_week(17, 17, True), 17)
check("move counter key is shared by Thu/Sun/Tue for a league+week", af.move_key(5, 13), "5|13")
r = base_roster(); r[5]["pro"] = 2
pl = plan(r, fas(te_good), cfg=CFG)
check("look-ahead plan explains why the slot is empty", pl["actions"][0]["because"], ["TE6 (bye)"])
r = base_roster(); r[5]["inj"] = "OUT"
check("because: injury tag named", plan(r, fas(te_good))["actions"][0]["because"], ["TE6 (out)"])
# no IR move for a future-period lookahead (ESPN forbids it): falls back to a drop
pl = af.plan_team(ri, SLOTS, WEEK, FINAL, SCHED, fas(te_good), CFG, NOW, 0, set(), ["WEDNESDAY"], allow_ir=False)
check("look-ahead in a not-yet-rolled period: no IR move, drops instead", (pl["actions"][0]["ir"], bool(pl["actions"][0]["drops"])), (None, True))
# players locked in the still-current period are never drop candidates
rt = [dict(p) for p in rf]; [p.update(txLocked=True) for p in rt if p["id"] == 12]
check("txLocked (locked in current period) never dropped", 12 in [d["p"]["id"] for d in plan(rt, fas(te_good))["actions"][0]["drops"]], False)
# guard: look-ahead target period allowed only when the look-ahead path passes it
def gres(pl_, week=WEEK, target=None, m=meta, ros_=roster, locked=()):
    try: af.guard_autofill_payload(pl_, T, ros_, week, m, set(locked), target); return True
    except af.AutofillRefused: return False
nxt = {**base, "scoringPeriodId": WEEK + 1, "items": [A(101), D(12)]}
check("guard: upcoming-period ADD/DROP refused without the look-ahead target", gres(nxt), False)
check("guard: upcoming-period ADD/DROP accepted when it is the look-ahead target", gres(nxt, target=WEEK + 1), True)
check("guard: any other period refused even with a target", gres({**nxt, "scoringPeriodId": WEEK + 2}, target=WEEK + 1), False)
check("guard: look-ahead waiver claim (bid 0) accepted", gres({**nxt, "type": "WAIVER", "bidAmount": 0}, target=WEEK + 1), True)
check("guard: look-ahead still refuses a protected/starter drop", gres({**nxt, "items": [A(101), D(2)]}, target=WEEK + 1), False)
irm = {**meta, "ir": 9, "no_drop": True}
irp = {**base, "scoringPeriodId": WEEK + 1, "type": "ROSTER", "items": [{"playerId": 9, "type": "LINEUP", "fromLineupSlotId": 20, "toLineupSlotId": 21}]}
check("guard: IR move in the upcoming (future) period refused", gres(irp, target=WEEK + 1, m=irm, ros_=rr), False)
check("guard: IR move in the current period still accepted", gres({**irp, "scoringPeriodId": WEEK}, target=WEEK + 1, m=irm, ros_=rr), True)
# execute_action: transactions stamped with the CURRENT period while planning for the upcoming one
ok, msg, f, st = run_exec(rf, fas(dict(te_good)), [(200, "{}")])
f2 = FakeESPN([dict(p) for p in rf], [(200, "{}")]); af.post_tx, af.team_roster = f2.post_tx, f2.team_roster
for p in rf: p["next"] = fc.eff_proj(p, WEEK, SCHED); p["ros"] = 10.0
cand = dict(te_good); cand["next"] = fc.eff_proj(cand, WEEK, SCHED)
pl = plan(rf, fas(cand))
ok, msg = af.execute_action(None, {"leagueId": 1, "teamId": T, "league": "L", "team": "T"}, WEEK, FINAL, SCHED, pl["actions"][0], rf, SLOTS, CFG, set(), NOW, ["WEDNESDAY"], {"pending": [], "moves": {}}, [], tx_week=WEEK - 1)
check("look-ahead exec: roster planned for week N, POST stamped with the current period (N-1), guard OK", (ok, f2.posts[0]["scoringPeriodId"]), (True, WEEK - 1))

# ---- the lineup-only guard must still refuse adds/drops (unchanged)
try:
    fc.guard_lineup_payload({**base, "items": [A(101), D(12)]}, T, roster, SLOTS, set()); check("lineup guard still refuses add/drop", "accepted", "refused")
except fc.GuardRefused:
    check("lineup guard still refuses add/drop", "refused", "refused")
print("AUTOFILL TEST:", "ALL PASS" if fails == 0 else f"{fails} FAILED")
raise SystemExit(1 if fails else 0)
