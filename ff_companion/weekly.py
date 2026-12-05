"""Cross-platform weekly runner (Windows/macOS/Linux), for cron, Task Scheduler or launchd.

Usage: python -m ff_companion.weekly [plan|waivers|lineups|sunday|sunday-plan|claims|claims-plan|autofill-plan|lookahead-plan|recap-plan|health-plan|suggest-plan]
  plan         (default) read-only lineup preview: set_lineups plan. No ESPN writes, no notifications.
  waivers      read-only waiver/free-agent suggestions (never adds, drops or claims); sends the summary
               through the optional notification hook. Typical schedule: the day before waivers process.
  lineups      LIVE: set_lineups run -> verify -> notification summary. LINEUP MOVES ONLY (guarded).
               Typical schedule: Thursday morning before the first game.
  sunday       LIVE late-inactive recheck: set_lineups run -> verify for the current week, using fresh
               injury tags (OUT / IR / SUSPENSION / INACTIVE; DOUBTFUL still discounted). Locked players
               (game already started) are never moved. Notifies through the optional hook ONLY if a
               lineup changed or an error occurred; stays silent when nothing changed.
  sunday-plan  Preview of the Sunday path: set_lineups plan -> verify. No ESPN writes, no notifications.
  claims       READ-ONLY waiver claim results: notifies which of your claims succeeded / failed / are pending.
               Silent when there is nothing new. Run it after your league's waivers process.
  claims-plan  Same, but print only: no notification and no state written.
  autofill-plan  Dry run of the optional empty-slot autofill (no writes, no notification): what it would add/drop.
  health-plan  Dry run of the Monday cron health notification (print only). claims sends it on Mondays; waivers catches up on Tuesdays.
  recap-plan   Dry run of the matchup recap (print only: no notification, no state written). `waivers` also runs the recap
               (non-fatal): your last decided matchup per league - score, W/L, top scorer, bench points - once per league per week.
  lookahead-plan Dry run of the autofill look-ahead for the UPCOMING week (what `waivers` would do after its suggestions).
  suggest-plan Dry run of the lineup suggestions (print only). `waivers` (upcoming week), `lineups` and `sunday` send them:
               an ACTIVE player parked in an IR slot who would start. Once per player per week; never a roster move.
  (waivers also runs the OPTIONAL look-ahead, only when "autofill": {"enabled": true}: after the suggestions and bye heads-up it
   checks the UPCOMING week's lineup and fixes a starting slot nobody can fill, with the same caps/protections/guard as below.)
  (lineups and sunday first run the OPTIONAL empty-slot autofill, only when config.json has "autofill": {"enabled": true}:
   if a required starting slot has nobody who can play (bye/OUT/IR/inactive/suspended) and no bench player can fill it, it
   adds the best player and drops the most logical bench player, with caps and protections; notifies only when it acts or
   fails. claims also runs `autofill settle` to report claims that landed or failed and set the lineup if one landed.)
  (claims also runs the cookie expiry check: warns ~21 days before the ESPN cookies expire, once a week.
   An ESPN 401/403 in any mode notifies once per failure streak; see ff_companion/cookie_watch.py.)
Writes data/logs/weekly_YYYYMMDD.log and a one-line data/logs/LAST_STATUS.
Once the current scoring period is past ESPN's finalScoringPeriod, or the season is marked complete, every mode
exits 0 quietly (`OK offseason (silent)`) after one cheap mStatus check. Playoff weeks still run.
If autofill or the Tuesday look-ahead exits non-zero, LAST_STATUS is non-OK and a notification is sent
(except in dry-run modes).
Exit 0 OK, 1 FAIL/WARN, 2 AUTH (cookies expired), 3 GUARD refused a payload."""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime

from .config import CFG, ROOT
from .notify import notify
from . import cookie_watch
from .espn_common import CACHE_ENV, CookiesExpired, season_gate

AUTOFILL_ON = bool((CFG.get("autofill") or {}).get("enabled"))

LOGDIR = CFG["data_dir"] / "logs"
REPORTS = CFG["data_dir"] / "reports"
TITLE = "Fantasy football"
MODES = ("plan", "waivers", "lineups", "sunday", "sunday-plan", "claims", "claims-plan", "autofill-plan", "lookahead-plan", "recap-plan", "health-plan",
         "suggest-plan")


def _load_report(name):
    try:
        return json.loads((REPORTS / name).read_text(encoding="utf-8"))
    except Exception as e:
        return {"_error": str(e), "teams": []}


def lineup_outcome(run_report, verify_report=None):
    """Return (summary, changed, errored) from lineup run/plan and verify report dicts.

    `changed` is True if any team has a non-empty moves list. `errored` is True if a team
    failed or verify reported a mismatch/fail. Used by the Sunday runner to decide whether
    to notify (notify when changed or errored; stay silent otherwise).
    """
    if not isinstance(run_report, dict) or run_report.get("_error") or "teams" not in run_report:
        err = (run_report or {}).get("_error", "no report")
        return f"(no report: {err})", False, True
    vs = {}
    if isinstance(verify_report, dict):
        vs = {t.get("league"): t.get("status") for t in verify_report.get("teams") or []}
    parts = []
    changed = False
    errored = False
    for t in run_report.get("teams") or []:
        if t.get("status") == "fail" and "err" in t:
            parts.append(f"{t.get('league', '?')}: ERROR {t['err'][:80]}")
            errored = True
            continue
        mv = t.get("moves") or []
        if mv:
            changed = True
        label = t.get("league") or t.get("team") or "?"
        s = f"{label} wk{t.get('week', '?')}: " + (
            f"{len(mv)} moves ({'; '.join(m.replace('->', ' to ') for m in mv[:6])})" if mv else "no changes needed"
        )
        if t.get("proj_after", t.get("proj_best")) is not None:
            s += f", proj {t.get('proj_after', t.get('proj_best'))}"
        if vs.get(t.get("league")) not in ("already", None):
            s += f" [verify: {vs.get(t['league'])}]"
            if vs.get(t.get("league")) in ("mismatch", "fail"):
                errored = True
        if t.get("status") == "fail":
            errored = True
        if t.get("warnings"):
            s += " | " + "; ".join(t["warnings"][:2])
        parts.append(s)
    for t in (verify_report or {}).get("teams") or []:
        if t.get("status") in ("mismatch", "fail"):
            errored = True
    return (" || ".join(parts) if parts else "see log"), changed, errored


def sunday_need_notify(run_report, verify_report=None, run_verify_text=""):
    """Return (summary, need_notify). Notify if any lineup moved or an error/mismatch occurred."""
    msg, changed, errored = lineup_outcome(run_report, verify_report)
    if run_verify_text and re.search(r"fail=[1-9]|mismatch=[1-9]", run_verify_text):
        errored = True
    return msg, (changed or errored)


def lineup_summary(report_name="lineup_run_latest.json"):
    run = _load_report(report_name)
    verify = _load_report("lineup_verify_latest.json")
    msg, _, _ = lineup_outcome(run, verify)
    return msg


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "plan"
    if mode not in MODES:
        sys.exit(__doc__)
    LOGDIR.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for old in LOGDIR.glob("*.log"):
        if now - old.stat().st_mtime > 60 * 86400:
            old.unlink()
    for old in LOGDIR.glob("crontab.bak*"):
        if now - old.stat().st_mtime > 30 * 86400:
            old.unlink()
    for old in LOGDIR.glob("bak-*"):
        if old.is_dir() and now - old.stat().st_mtime > 30 * 86400:
            shutil.rmtree(old, ignore_errors=True)
    cache_path = LOGDIR / ".espn_cache.json"
    try:
        cache_path.unlink()
    except FileNotFoundError:
        pass
    os.environ[CACHE_ENV] = str(cache_path)
    log = LOGDIR / f"weekly_{datetime.now():%Y%m%d}.log"
    status_file = LOGDIR / "LAST_STATUS"
    ts = lambda: datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    notify_on_fault = mode not in ("plan", "sunday-plan", "claims-plan", "autofill-plan", "lookahead-plan", "recap-plan", "health-plan",
                                   "suggest-plan")

    def _clear_cache():
        try:
            cache_path.unlink()
        except FileNotFoundError:
            pass
        os.environ.pop(CACHE_ENV, None)
    import atexit
    atexit.register(_clear_cache)

    autofill_rc = [0]
    autofill_label = [""]

    def fail_if_autofill():
        if autofill_rc[0]:
            status(f"FAIL {mode} {autofill_label[0]} rc={autofill_rc[0]}. Log: {log}", 1, push=notify_on_fault)

    def write(msg):
        with log.open("a", encoding="utf-8") as f:
            f.write(msg + "\n")

    def status(msg, code, push=False):
        status_file.write_text(f"{ts()} {msg}\n", encoding="utf-8")
        write(f"{ts()} STATUS: {msg}")
        print(msg)
        if push and code == 2:  # auth failure: notify once per failure streak
            cookie_watch.authfail()
        elif push:
            write(f"notify: {notify(TITLE, msg[:900])}")
        sys.exit(code)

    def step(label, *args, fatal=True):
        write(f"--- {ts()} {label}: {' '.join(args)}")
        try:
            p = subprocess.run([sys.executable, "-m", *args], cwd=ROOT, capture_output=True, text=True, timeout=1200)
            out, rc = p.stdout + p.stderr, p.returncode
        except subprocess.TimeoutExpired:
            out, rc = "timeout", 124
        write(out.rstrip())
        write(f"--- {ts()} {label} exit={rc}")
        if re.search(r"cookies expired|POST 40[13]", out, re.I):
            status(f"FAIL AUTH ({label}): ESPN sign-in expired - refresh espn_s2/SWID (see README). Log: {log}", 2, push=notify_on_fault)
        if "GUARD REFUSED" in out:
            status(f"FAIL GUARD ({label}): lineup-only guard refused a payload; nothing was sent for it. Log: {log}", 3, push=notify_on_fault)
        if "AUTOFILL REFUSED" in out:
            write("autofill guard refused a move; nothing was sent for it (lineups continue)")
        if rc != 0 and not fatal:
            write(f"{label} failed (exit={rc}); continuing")
            if "autofill" in label.lower() or "look-ahead" in label.lower() or "lookahead" in label.lower():
                autofill_rc[0] = rc
                autofill_label[0] = label
        elif rc != 0:
            status(f"FAIL ({label}) exit={rc}. Log: {log}", 1, push=notify_on_fault)
        return out

    write(f"===== {ts()} ff_companion.weekly mode={mode} =====")
    try:
        kind, detail = season_gate()
    except CookiesExpired:
        status(f"FAIL AUTH: ESPN sign-in expired - refresh espn_s2/SWID (see README). Log: {log}", 2, push=notify_on_fault)
    write(f"{kind} {detail}")
    if kind == "OFFSEASON":
        write(f"{ts()} offseason: {detail} -- silent exit")
        status("OK offseason (silent)", 0)
    if mode == "plan":
        out = step("set_lineups plan", "ff_companion.set_lineups", "plan")
        done = [l for l in out.splitlines() if l.startswith("DONE mode=")]
        summary = done[-1][5:] if done else "no DONE summary line"
        if not done or re.search(r"fail=[1-9]", summary):
            status(f"WARN plan | {summary}. Log: {log}", 1)
        status(f"OK plan | {summary}", 0)
    elif mode == "waivers":
        out = step("waivers", "ff_companion.waivers")
        if AUTOFILL_ON:   # look-ahead: fix a starting slot that will be empty in the UPCOMING week (notifies itself)
            step("autofill look-ahead", "ff_companion.autofill", "run", "--lookahead", fatal=False)
        step("suggestions (upcoming week)", "ff_companion.suggest", "run", "--lookahead", fatal=False)   # notification only
        step("matchup recap", "ff_companion.recap", fatal=False)   # read-only; a failure is logged only
        step("cron health (catch-up)", "ff_companion.health", fatal=False)   # read-only; Tuesday catch-up if Monday never sent it
        errors = sum(1 for l in out.splitlines() if l.startswith("ERROR:"))
        if errors:
            fail_if_autofill()
            status(f"WARN waivers: {errors} league(s) failed. Log: {log}", 1)
        fail_if_autofill()
        status("OK waivers", 0)
    elif mode == "health-plan":
        out = step("cron health (dry run)", "ff_companion.health", "--no-push", fatal=False)
        print(out.rstrip())
        status("OK health-plan (dry run, no notification)", 0)
    elif mode == "suggest-plan":
        out = step("suggestions (dry run)", "ff_companion.suggest", "plan", fatal=False)
        print(out.rstrip())
        status("OK suggest-plan (dry run, no notification)", 0)
    elif mode == "recap-plan":
        out = step("matchup recap (dry run)", "ff_companion.recap", "--no-push", fatal=False)
        print(out.rstrip())
        status("OK recap-plan (dry run, no notification)", 0)
    elif mode in ("claims", "claims-plan"):
        extra = ["--dry-run"] if mode == "claims-plan" else []
        step("claims", "ff_companion.claims", *extra)
        if mode == "claims":
            cookie_watch.ok()
            cookie_watch.check()
            step("cron health", "ff_companion.health", fatal=False)   # read-only; Monday notification, once per week
            if AUTOFILL_ON:
                # autofill waiver claims: report landed/failed; if one landed, set the lineup (lineup-only guard)
                if "NEEDS_LINEUP=1" in step("autofill settle", "ff_companion.autofill", "settle", fatal=False):
                    step("set_lineups run", "ff_companion.set_lineups", "run")
                    step("set_lineups verify", "ff_companion.set_lineups", "verify")
                    write(f"notify: {notify('Lineup after autofill claim', lineup_summary()[:900])}")
        fail_if_autofill()
        status(f"OK {mode}", 0)
    elif mode == "lookahead-plan":
        step("autofill look-ahead plan", "ff_companion.autofill", "plan", "--lookahead")
        fail_if_autofill()
        status("OK lookahead-plan", 0)
    elif mode == "autofill-plan":
        step("autofill plan", "ff_companion.autofill", "plan")
        fail_if_autofill()
        status("OK autofill-plan", 0)
    elif mode == "lineups":
        if AUTOFILL_ON:
            step("autofill run", "ff_companion.autofill", "run", fatal=False)   # narrow add/drop for an unfillable slot; notifies itself
        step("suggestions", "ff_companion.suggest", "run", fatal=False)   # notification only, never a roster move
        run_out = step("set_lineups run", "ff_companion.set_lineups", "run")
        ver_out = step("set_lineups verify", "ff_companion.set_lineups", "verify")
        msg = lineup_summary()
        write(f"notify: {notify('FF lineups set', msg[:900] or f'see log {log}')}")
        if re.search(r"fail=[1-9]|mismatch=[1-9]", run_out + ver_out):
            fail_if_autofill()
            status(f"WARN lineups: {msg}", 1)
        fail_if_autofill()
        status(f"OK lineups: {msg}", 0)
    else:
        # sunday / sunday-plan
        dry = mode == "sunday-plan"
        if AUTOFILL_ON:
            step("autofill plan" if dry else "autofill run", "ff_companion.autofill", "plan" if dry else "run", fatal=False)
        step("suggestions" + (" (dry run)" if dry else ""), "ff_companion.suggest", "plan" if dry else "run", fatal=False)
        if dry:
            run_out = step("set_lineups plan", "ff_companion.set_lineups", "plan")
            report_name = "lineup_plan_latest.json"
        else:
            run_out = step("set_lineups run", "ff_companion.set_lineups", "run")
            report_name = "lineup_run_latest.json"
        ver_out = step("set_lineups verify", "ff_companion.set_lineups", "verify")
        combined = run_out + ver_out
        msg, should = sunday_need_notify(_load_report(report_name), _load_report("lineup_verify_latest.json"), combined)
        run_failed = bool(re.search(r"fail=[1-9]", run_out))
        verify_issue = bool(re.search(r"fail=[1-9]|mismatch=[1-9]", combined))
        if dry:
            write(f"sunday-plan preview: would_notify={int(should)} no writes, no notification; msg={msg}")
            # Verify mismatch is expected on a preview (moves were not applied). Fail only if plan itself failed.
            if run_failed:
                fail_if_autofill()
                status(f"WARN sunday-plan (preview, no writes, no notification): {msg}", 1)
            fail_if_autofill()
            status(f"OK sunday-plan (preview, no writes, no notification): {msg}", 0)
        if should or verify_issue:
            write(f"notify: {notify('FF late inactives', msg[:900] or f'see log {log}')}")
        else:
            write("sunday: no lineup changes, no notification")
        if verify_issue:
            fail_if_autofill()
            status(f"WARN sunday: {msg}", 1)
        fail_if_autofill()
        status(f"OK sunday: {msg}", 0)


if __name__ == "__main__":
    main()
