"""Shared offline fixtures for the lineup-accuracy tests (no network, no cookies)."""
from ff_companion import espn_common as fc

QB, RB, WR, TE, DST, FLEX, BE, IR = 0, 2, 4, 6, 16, 23, 20, 21
ELIG = {"QB": [0, 7, 20, 21], "RB": [2, 3, 23, 7, 20, 21], "WR": [4, 3, 5, 23, 7, 20, 21], "TE": [6, 5, 23, 7, 20, 21], "D/ST": [16, 20, 21]}
SLOTS = {"0": 1, "2": 2, "4": 2, "6": 1, "16": 1, "23": 1, "20": 4, "21": 2}
WEEK = 14
SUN1, SUN4, SNF, MNF = 1_000_000, 1_010_000, 1_030_000, 1_100_000   # kickoff ms (relative order is what matters)

def sched(teams=None):
    """pro team id -> {"abbrev", "bye", "games": {WEEK: [kickoff]}}"""
    out = {}
    for tid, (abbrev, kick) in (teams or {}).items():
        out[tid] = {"abbrev": abbrev, "bye": None, "games": {WEEK: [kick]} if kick else {}}
    return out

def P(pid, name, pos, slot, proj, pro=1, inj="ACTIVE", own=50.0, locked=False):
    return {"id": pid, "name": name, "pos": pos, "posId": {"QB": 1, "RB": 2, "WR": 3, "TE": 4, "D/ST": 16}[pos], "elig": list(ELIG[pos]),
            "pro": pro, "inj": inj, "injured": inj != "ACTIVE", "slot": slot, "lineupLocked": locked, "status": "ONTEAM",
            "own": own, "raw": {"stats": [{"statSourceId": 1, "statSplitTypeId": 1, "scoringPeriodId": WEEK, "seasonId": fc.SEASON,
                                           "appliedTotal": proj},
                                          {"statSourceId": 1, "statSplitTypeId": 0, "seasonId": fc.SEASON, "appliedAverage": proj}]}}

class Checker:
    def __init__(self, name): self.name, self.fails = name, 0
    def check(self, label, got, expected):
        ok = got == expected
        print(("PASS  " if ok else "FAIL  ") + label + ("" if ok else f": got {got!r} expected {expected!r}"))
        self.fails += 0 if ok else 1
    def close(self):
        print(f"{self.name}:", "ALL PASS" if self.fails == 0 else f"{self.fails} FAILED")
        raise SystemExit(1 if self.fails else 0)

def acc_with(overrides=None):
    """Accuracy settings = config defaults with `overrides` merged on top (deep copy; CFG is not modified)."""
    import copy
    from ff_companion.config import _merge
    return _merge(copy.deepcopy(fc.acc_cfg()), copy.deepcopy(overrides or {}))
