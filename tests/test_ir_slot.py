"""Offline tests for the IR-slot suggestion (notification only; no network, never a move).
Run: python -m tests.test_ir_slot"""
from ff_companion import espn_common as fc
from ff_companion import suggest
from ff_companion.suggest import ir_slot_candidates, once_key, drop_text
from tests.acc_fixtures import P, sched, WEEK, SUN1, SLOTS, QB, RB, WR, TE, DST, FLEX, BE, IR, Checker

c = Checker("IR-SLOT TEST")
sc = sched({1: ("AAA", SUN1)})
proj = lambda p: fc.eff_proj(p, WEEK, sc)
base = [P(1, "QB One", "QB", QB, 18.3), P(2, "RB One", "RB", RB, 17.6), P(3, "RB Two", "RB", RB, 14.2), P(4, "WR One", "WR", WR, 10.7),
        P(5, "WR Two", "WR", WR, 7.8), P(6, "TE One", "TE", TE, 8.5), P(7, "Team D/ST", "D/ST", DST, 6.9), P(8, "WR Flex", "WR", FLEX, 8.6),
        P(9, "WR Bench", "WR", BE, 6.1), P(10, "WR Bench2", "WR", BE, 5.8), P(11, "TE Hurt", "TE", BE, 0, inj="OUT"), P(12, "QB Two", "QB", BE, 0)]
ros = base + [P(13, "RB Healthy", "RB", IR, 11.7), P(14, "RB Healthy2", "RB", IR, 8.5)]
w = {p["id"]: proj(p) for p in ros}
cand = ir_slot_candidates(ros, SLOTS, w, set(), 0.5)
c.check("healthy IR-slot RB suggested first", cand[0]["p"]["id"], 13)
c.check("he starts at FLEX and pushes out the weakest starter (WR Two 7.8; flex WR shifts to WR)",
        (cand[0]["slot"], cand[0]["beats"]["id"], cand[0]["beats_proj"], cand[0]["proj"], cand[0]["gain"]), (FLEX, 5, 7.8, 11.7, 3.9))
c.check("second healthy IR-slot RB (+0.7) suggested too", [x["p"]["id"] for x in cand], [13, 14])
c.check("min_gain 1.0 drops the marginal one", [x["p"]["id"] for x in ir_slot_candidates(ros, SLOTS, w, set(), 1.0)], [13])
ros_out = base + [P(13, "RB Out", "RB", IR, 11.7, inj="OUT")]
c.check("OUT player in IR slot: no suggestion", ir_slot_candidates(ros_out, SLOTS, {p["id"]: proj(p) for p in ros_out}, set(), 0.5), [])
ros_ir = base + [P(13, "RB IR", "RB", IR, 11.7, inj="INJURY_RESERVE")]
c.check("IR-tagged player: no suggestion", ir_slot_candidates(ros_ir, SLOTS, {p["id"]: proj(p) for p in ros_ir}, set(), 0.5), [])
c.check("locked starters can't be beaten", ir_slot_candidates(ros, SLOTS, w, {8, 5, 3, 2}, 0.5), [])
c.check("min_gain respected", ir_slot_candidates(ros, SLOTS, w, set(), 5.0), [])
c.check("once-per-week key", once_key("ir", 123, 14, 13), "ir|123|14|13")
c.check("drop text, open spot", drop_text(None), "open roster spot, no drop needed")
c.check("drop text, suggested drop", drop_text([{"p": {"name": "QB Two", "pos": "QB"}, "why": "lowest rest-of-season value on the bench"}]),
        "roster is full: suggested drop QB Two (QB) (lowest rest-of-season value on the bench)")
c.check("suggest module has no write path", any(hasattr(suggest, n) for n in ("post_lineup", "post_tx", "execute_action", "post_espn")), False)
c.check("default config: enabled, min_gain 0.5", (suggest.acc().get("ir_suggest") or {}).get("min_gain"), 0.5)
c.close()
