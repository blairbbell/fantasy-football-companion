"""Offline tests for the Sleeper projection blend (no network, no cookies).
Run: python -m tests.test_sleeper"""
import os, tempfile, shutil, atexit
_TMP = tempfile.mkdtemp(); atexit.register(shutil.rmtree, _TMP, True)
os.environ["FF_RUN_CACHE"] = os.path.join(_TMP, "cache.json")
from ff_companion import espn_common as fc
from tests.acc_fixtures import P, sched, WEEK, SUN1, BE, Checker, acc_with

c = Checker("SLEEPER TEST")
payload = [
    {"team": "DET", "player": {"first_name": "Jean-Luc", "last_name": "St. Pierre", "position": "WR", "team": "DET"}, "stats": {"pts_half_ppr": 16.0}},
    {"team": "BUF", "player": {"first_name": "Marcus", "last_name": "Hill", "position": "RB", "team": "BUF"}, "stats": {"pts_half_ppr": 20.0, "pts_ppr": 23.0}},
    {"team": "SF", "player_id": "SF", "player": {"first_name": "San Francisco", "last_name": "49ers", "position": "DEF", "team": "SF"}, "stats": {"pts_half_ppr": 8.0}},
    {"team": "WAS", "player": {"first_name": "Some", "last_name": "Guy", "position": "TE", "team": "WAS"}, "stats": {"pts_half_ppr": 6.0}},
    {"team": "KC", "player": {"first_name": "No", "last_name": "Points", "position": "WR"}, "stats": {}},
]
c.check("norm_name strips suffix/punctuation", fc.norm_name("Marcus Hill III"), "marcus hill")
c.check("norm_name hyphen and periods", fc.norm_name("Jean-Luc St. Pierre"), "jean luc st pierre")
c.check("team alias WSH->WAS", fc.norm_team("WSH"), "WAS")
rows = fc.sleeper_rows(payload)
c.check("rows skip entries without points", len(rows), 4)
c.check("scoring_key pts_ppr", fc.sleeper_rows(payload, "pts_ppr"), [["marcus hill", "RB", "BUF", 23.0]])
idx = fc.sleeper_index(rows)
sc = sched({1: ("DET", SUN1), 2: ("BUF", SUN1), 3: ("SF", SUN1), 4: ("WSH", SUN1), 5: ("MIA", SUN1)})
c.check("match name+team+pos", fc.sleeper_lookup(idx, P(1, "Jean-Luc St. Pierre", "WR", BE, 14, pro=1), sc), 16.0)
c.check("suffix handled (Hill III)", fc.sleeper_lookup(idx, P(2, "Marcus Hill III", "RB", BE, 18, pro=2), sc), 20.0)
c.check("D/ST matched by team", fc.sleeper_lookup(idx, P(3, "49ers D/ST", "D/ST", BE, 6, pro=3), sc), 8.0)
c.check("ESPN WSH matches Sleeper WAS", fc.sleeper_lookup(idx, P(4, "Some Guy", "TE", BE, 5, pro=4), sc), 6.0)
c.check("team mismatch -> no match", fc.sleeper_lookup(idx, P(5, "Marcus Hill", "RB", BE, 18, pro=5), sc), None)
c.check("position mismatch -> no match", fc.sleeper_lookup(idx, P(2, "Marcus Hill", "WR", BE, 18, pro=2), sc), None)
acc = acc_with({"sleeper": {"weight": 0.5}})
d = {}
c.check("blend 50/50", fc.lineup_proj(P(1, "Jean-Luc St. Pierre", "WR", BE, 14, pro=1), WEEK, sc, acc, idx, d), 15.0)
c.check("detail logs both sources", (d["espn"], d["sleeper"], d["blend"]), (14, 16.0, 15.0))
c.check("configurable weight 0.25", fc.lineup_proj(P(1, "Jean-Luc St. Pierre", "WR", BE, 14, pro=1), WEEK, sc, acc_with({"sleeper": {"weight": 0.25}}), idx), 14.5)
c.check("no match -> ESPN only", fc.lineup_proj(P(9, "Nobody Here", "WR", BE, 11, pro=1), WEEK, sc, acc, idx), 11)
c.check("no Sleeper index -> ESPN only", fc.lineup_proj(P(1, "Jean-Luc St. Pierre", "WR", BE, 14, pro=1), WEEK, sc, acc, None), 14)
c.check("OUT still 0 even with Sleeper", fc.lineup_proj(P(1, "Jean-Luc St. Pierre", "WR", BE, 14, pro=1, inj="OUT"), WEEK, sc, acc, idx), 0.0)
c.check("ESPN 0 stays 0 (no Sleeper-only start)", fc.lineup_proj(P(1, "Jean-Luc St. Pierre", "WR", BE, 0, pro=1), WEEK, sc, acc, idx), 0.0)
c.check("eff_proj (waivers) stays ESPN-only", fc.eff_proj(P(1, "Jean-Luc St. Pierre", "WR", BE, 14, pro=1), WEEK, sc), 14)
c.check("default weight is 0.5", fc.acc_cfg()["sleeper"]["weight"], 0.5)

class R:
    def __init__(self, data): self.data = data
    def raise_for_status(self): pass
    def json(self): return self.data
calls = []; hdrs = []
def fake_get(url, timeout=None, headers=None):
    calls.append(url); hdrs.append(dict(headers or {})); return R(payload)
got = fc.fetch_sleeper(WEEK, acc, http_get=fake_get)
c.check("fetch builds index", got.get(("marcus hill", "RB", "BUF")), 20.0)
fc.fetch_sleeper(WEEK, acc, http_get=fake_get)
c.check("second call served from per-run cache (one fetch per run)", len(calls), 1)
c.check("URL has season/week", str(fc.SEASON) in calls[0] and f"/{WEEK}?" in calls[0], True)
c.check("no cookie header sent to Sleeper", any(k.lower() == "cookie" for h in hdrs for k in h), False)
def boom(url, timeout=None, headers=None): raise OSError("down")
c.check("failure -> None (ESPN fallback, non-fatal)", fc.fetch_sleeper(WEEK + 1, acc, http_get=boom), None)
c.check("failure cached: no retry storm in the same run", fc.fetch_sleeper(WEEK + 1, acc, http_get=fake_get), None)
c.check("disabled -> None", fc.fetch_sleeper(WEEK + 2, acc_with({"sleeper": {"enabled": False}}), http_get=fake_get), None)
c.check("weight 0 -> None", fc.fetch_sleeper(WEEK + 3, acc_with({"sleeper": {"weight": 0}}), http_get=fake_get), None)
c.close()
