"""No-network tests for ESPN POST retry: one retry on network/5xx, never on 4xx, landed check prevents a double submit.
Run: python -m tests.test_post_retry
"""
import requests
from ff_companion import espn_common as fc

fails = 0

def check(name, got, exp):
    global fails
    if got != exp:
        print(f"FAIL  {name}: got {got!r} expected {exp!r}")
        fails += 1
    else:
        print(f"PASS  {name}")

class FakeResp:
    def __init__(self, code, text="ok"):
        self.status_code = code
        self.text = text
    def json(self):
        return {"status": self.status_code, "text": self.text}

class ScriptSession:
    def __init__(self, script):
        self.script = list(script)
        self.calls = 0
        self.payloads = []
    def post(self, url, json=None, timeout=60, headers=None):
        self.calls += 1
        self.payloads.append(json)
        item = self.script.pop(0) if self.script else requests.ConnectionError("no more")
        if isinstance(item, Exception):
            raise item
        return item

def main():
    # 200: no retry
    s = ScriptSession([FakeResp(200)])
    r = fc.post_espn(s, "http://example/tx", {"a": 1}, backoff=0)
    check("2xx: no retry", (s.calls, r.status_code), (1, 200))

    # 400/409/401: never retry
    for code in (400, 401, 403, 409, 422):
        s = ScriptSession([FakeResp(code, "no"), FakeResp(200)])
        r = fc.post_espn(s, "http://example/tx", {"a": 1}, backoff=0)
        check(f"{code}: no retry", (s.calls, r.status_code), (1, code))

    # 503 then 200: one retry
    s = ScriptSession([FakeResp(503, "busy"), FakeResp(200, "ok")])
    r = fc.post_espn(s, "http://example/tx", {"a": 1}, backoff=0)
    check("5xx then 200: one retry", (s.calls, r.status_code), (2, 200))

    # network error then 200: one retry
    s = ScriptSession([requests.ConnectionError("reset"), FakeResp(200)])
    r = fc.post_espn(s, "http://example/tx", {"a": 1}, backoff=0)
    check("network error then 200: one retry", (s.calls, r.status_code), (2, 200))

    # 5xx twice: exactly one retry, returns the second 5xx
    s = ScriptSession([FakeResp(502), FakeResp(502)])
    r = fc.post_espn(s, "http://example/tx", {"a": 1}, backoff=0)
    check("5xx twice: exactly one retry, returns second response", (s.calls, r.status_code), (2, 502))

    # network twice, not landed: one retry then the error is raised
    s = ScriptSession([requests.Timeout("t1"), requests.Timeout("t2")])
    raised = False
    try:
        fc.post_espn(s, "http://example/tx", {"a": 1}, backoff=0)
    except requests.Timeout:
        raised = True
    check("network twice, not landed: retried once then raised", (s.calls, raised), (2, True))

    # 5xx but already landed: no second POST
    s = ScriptSession([FakeResp(503), FakeResp(200)])
    r = fc.post_espn(s, "http://example/tx", {"a": 1}, landed_check=lambda: True, backoff=0)
    check("5xx already landed: no retry POST", (s.calls, r.status_code, getattr(r, "already", False)), (1, 200, True))

    # network error but already landed: no second POST
    s = ScriptSession([requests.ConnectionError("x"), FakeResp(200)])
    r = fc.post_espn(s, "http://example/tx", {"a": 1}, landed_check=lambda: True, backoff=0)
    check("network error already landed: no retry POST", (s.calls, r.status_code, getattr(r, "already", False)), (1, 200, True))

    # landed_check becomes true only after the first failure (e.g. the 5xx actually applied)
    hits = {"n": 0}
    def later():
        hits["n"] += 1
        return hits["n"] >= 1
    s = ScriptSession([FakeResp(500), FakeResp(200)])
    r = fc.post_espn(s, "http://example/tx", {"a": 1}, landed_check=later, backoff=0)
    check("5xx then landed before retry: no second POST", (s.calls, r.status_code, getattr(r, "already", False)), (1, 200, True))

    # post_lineup uses post_espn; a 4xx from a valid payload is not retried
    # (guard still runs first — use a valid lineup payload and a fake session)
    slots = {"0": 1, "2": 2, "4": 2, "6": 1, "16": 1, "20": 4, "21": 2, "23": 1}
    roster = [{"id": 1, "slot": 0, "elig": [0, 7, 20, 21]}, {"id": 2, "slot": 20, "elig": [2, 3, 23, 7, 20, 21]}]
    payload = {"isLeagueManager": False, "teamId": 7, "type": "ROSTER", "scoringPeriodId": 10,
               "executionType": "EXECUTE", "items": [
                   {"playerId": 1, "type": "LINEUP", "fromLineupSlotId": 0, "toLineupSlotId": 20},
               ]}
    s = ScriptSession([FakeResp(409, "conflict"), FakeResp(200)])
    # landed_check would hit team_roster (network). Patch it off by stubbing post_espn path:
    # call post_lineup with a session; lineup_items_landed will fail closed (exception -> not landed)
    # We stub team_roster so a 409 does not attempt a roster fetch retry anyway (4xx skips that).
    out = fc.post_lineup(s, 1, payload, 7, roster, slots, set())
    check("post_lineup 409 is not retried", (s.calls, out["status"]), (1, 409))

    s = ScriptSession([FakeResp(503), FakeResp(201, "ok")])
    # Avoid a real roster fetch on landed_check by making team_roster raise (treated as not landed)
    orig = fc.team_roster
    fc.team_roster = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no fetch in unit test"))
    try:
        out = fc.post_lineup(s, 1, payload, 7, roster, slots, set())
        check("post_lineup 503 then 201: one retry", (s.calls, out["status"]), (2, 201))
    finally:
        fc.team_roster = orig

    print("POST RETRY TEST:", "ALL PASS" if fails == 0 else "FAILED")
    return fails

def test_post_retry():  # pytest entry point
    assert main() == 0


if __name__ == "__main__":
    raise SystemExit(main())
