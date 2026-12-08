# Fantasy Football Companion

A small, local, browserless companion for **ESPN Fantasy Football** managers. It runs on any machine with
Python 3 (a Raspberry Pi works well), handles one or several leagues at once, and:

- **Discovers** every football team on your ESPN account (or uses the leagues you list in `config.json`).
- **Suggests waiver / free-agent pickups** each week by comparing the best available players with your weakest
  droppable players, using next week's best-lineup projection and rest-of-season strength (byes and injuries
  counted). **Suggestions only:** it never adds, drops, claims or bids.
- **Optimizes your weekly lineup** (Hungarian assignment over your league's lineup slots, including FLEX / OP /
  D/ST / K) from ESPN's weekly projections. Players on bye, without a game, or tagged OUT / IR / SUSPENSION / INACTIVE never
  start; DOUBTFUL players are discounted; players whose game has started are never moved.
- **Writes lineup moves only.** Every write goes through a guard that refuses anything other than a lineup-slot
  move between players already on your own roster: no adds, drops, waiver claims, trades or IR moves.
- **Optional empty-slot autofill (off by default).** If you turn it on and a required starting slot has nobody who can
  play (bye / OUT / IR / inactive, nobody on the bench to cover), it adds the best available player and drops the most
  logical bench player, under strict caps, protections and its own separate guard. See [Empty-slot autofill](#empty-slot-autofill-optional-off-by-default).
- Includes a **cross-platform weekly runner** (defaults to a read-only preview) with logs, a one-line status file,
  and an **optional, pluggable notification hook** (any command or a plain-text POST URL such as ntfy).

> **Unofficial tool.** This project is not affiliated with, endorsed by, or supported by ESPN or The Walt Disney Company.
> It uses undocumented ESPN fantasy API endpoints that can change or break at any time. You are responsible for
> complying with ESPN's Terms of Use and your league's rules. Use it only for teams you manage, and at your own risk.

## Quick start

Full per-OS instructions (Windows, macOS, Linux), scheduling and troubleshooting: **[docs/SETUP.md](docs/SETUP.md)**.

```bash
git clone https://github.com/blairbbell/fantasy-football-companion.git
cd fantasy-football-companion
python3 -m venv .venv && source .venv/bin/activate     # Windows: py -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp config.example.json config.json                     # Windows: Copy-Item config.example.json config.json
cp .env.example .env                                   # then add your ESPN cookies (and league ids)
python -m tests.test_guard                             # offline self-test of the write guard
python -m tests.test_trending                          # offline self-test of the trending-pickups ranking
python -m tests.test_streaming                         # offline self-test of the streaming D/ST suggestion
python -m tests.test_playoff                           # offline self-test of the playoff picture
python -m tests.test_recap                             # offline self-test of the matchup recap
python -m tests.test_health                            # offline self-test of the weekly cron health check
python -m tests.test_weekly                            # offline self-test of the Sunday notify decision
python -m tests.test_offseason                         # offline self-test of the offseason gate and fetch cache
python -m tests.test_post_retry                        # offline self-test of ESPN POST retry
python -m ff_companion.discover                        # optional: auto-detect your football teams
python -m ff_companion.set_lineups                     # preview lineup moves (no writes)
python -m ff_companion.waivers --no-push               # pickup suggestions (read-only)
```

This is a command-line tool: there is no web UI, URL or port. Results are written to `data/`.

## Requirements

- Python 3.9+
- `requests` (`pip install -r requirements.txt`)
- Optional: `flock` (standard on Linux) for the lock in `scripts/weekly.sh`; `python -m ff_companion.weekly` works on every OS

## Configuration

`config.json`, `.env`, cookie files and everything under `data/` are git-ignored.

| Key | Meaning |
| --- | --- |
| `season` | ESPN `seasonId`; for football it is the year the season **starts**. Defaults to the current NFL season year from the calendar (August–July). Override in `config.json` or with `FF_SEASON`. |
| `leagues` | List of `{"league_id", "team_id", "name"}`. `name` is just a local label. Leave the list empty to use `data/leagues.json` written by `discover` |
| `doubtful_factor` | Multiplier on a DOUBTFUL player's weekly projection (default `0.5`) |
| `trending` | Trending-pickups list: `min_change` (minimum weekly ownership gain in points) and `top_n` (how many to show) |
| `playoff` | Playoff picture in the waivers report (standings, games back, remaining schedule strength): `enabled` (default true) |
| `recap` | Matchup recap notification after the waivers run: `enabled` (default true) |
| `health` | Weekly cron health notification: `enabled` (default true) and optional `schedule`, a list of {"mode", "days"} for the runs you expect (default: waivers Tue, lineups Thu, sunday Sun, claims daily) |
| `streaming` | Streaming D/ST suggestion: `min_gain` (edge needed over your best D/ST), `opp_weight` / `opp_cap` (opponent factor), `lookback` (played weeks used), `alternates` (runner-ups listed) |
| `waivers` | Tuning for suggestions: how many free agents / drop candidates to compare, max suggestions per team, and the rest-of-season discount for injured players |
| `notify_command` / `notify_url` | Optional notification hook (see below) |
| `data_dir` / `cookies_file` | Where reports/logs and the cookie file live (relative to the repo root) |

Lineup slots, roster size, bench and IR counts, scoring and waiver settings are read from ESPN at run time, so
you do not need to copy them into the config.

Environment overrides: `FF_SEASON`, `FF_LEAGUE_ID` + `FF_TEAM_ID` (+ `FF_LEAGUE_NAME`) for a single league,
`FF_DATA_DIR`, `FF_CONFIG`, `ESPN_COOKIES_FILE`, `ESPN_S2`, `ESPN_SWID`, `FF_NOTIFY_CMD`, `FF_NOTIFY_URL`.

### Authentication

ESPN leagues need the two cookies from a logged-in browser session, `espn_s2` and `SWID`.

1. Log in at fantasy.espn.com in your browser.
2. Open DevTools → Application/Storage → Cookies → `espn.com`, and copy `espn_s2` and `SWID` (keep the braces on SWID).
3. Either put them in `.env` as `ESPN_S2` / `ESPN_SWID`, or copy `espn_cookies.example.json` to `espn_cookies.json`
   and fill it in (`chmod 600 espn_cookies.json`). `espn_s2_expires` (epoch seconds) is optional and enables an
   expiry warning.

These cookies give full access to your ESPN account. Never commit, paste or share them. They stop working when
you log out or change your password; the tools report "cookies expired" on HTTP 401/403.

### Notifications (optional)

Nothing is sent anywhere unless you configure a hook:

- `notify_command` / `FF_NOTIFY_CMD`: run as `<command> "<title>" "<message>"`. Point it at your own script for
  Pushover, Telegram, a chat webhook, email, etc. Quiet hours are up to your script.
- `notify_url` / `FF_NOTIFY_URL`: the message is POSTed as plain text with a `Title` header (works with ntfy).

Test it with `python -m ff_companion.notify "Test" "Hello"`. Without a hook, messages are printed and logged.

## Usage

```bash
python -m ff_companion.discover            # read-only: find your football teams -> data/leagues.json
python -m ff_companion.waivers             # read-only pickup suggestions -> data/reports/waivers_YYYYMMDD.md (+ notification)
python -m ff_companion.waivers --no-push   # same, without the notification
python -m ff_companion.set_lineups         # plan (read-only; builds the payload and checks it with the guard, sends nothing)
python -m ff_companion.set_lineups plan 12 # preview a future week
python -m ff_companion.set_lineups run     # WRITES lineup changes to ESPN for the current week
python -m ff_companion.set_lineups verify  # re-reads lineups and reports anything not optimal
python -m tests.test_guard                 # proves the write guard blocks non-lineup payloads (no network)
python -m tests.test_weekly                # proves the Sunday path notifies only on a change or error (no network)
python -m tests.test_claims                # offline test of the waiver claim result logic
python -m tests.test_ir                    # offline test of the bench IR suggestion logic
python -m tests.test_bye                   # offline test of the bye-week heads-up logic
python -m tests.test_autofill              # offline test of the optional empty-slot autofill (trigger, drop choice, protections, caps, guard)
python -m ff_companion.autofill plan       # dry run: would anything need an add/drop this week? (never writes)
python -m ff_companion.autofill plan --week 13   # preview a future week (byes!)
python -m ff_companion.autofill plan --lookahead # preview the upcoming week's lineup (what the waivers run would fix)
python -m tests.test_cookie_watch          # offline test of the cookie expiry / auth-failure notification logic
python -m tests.test_offseason             # offline test of the offseason gate, calendar season, and per-run fetch cache
python -m tests.test_post_retry            # offline test of ESPN POST retry (5xx/network only; no double-submit)
python -m tests.test_ir_slot               # offline test of the IR-slot suggestion (ACTIVE player parked in IR who would start)
python -m tests.test_sleeper               # offline test of the Sleeper projection blend (matching, fallback, cache)
python -m ff_companion.suggest plan        # dry run of the lineup suggestions (never writes, never notifies)
```

Weekly automation (any OS):

```bash
python -m ff_companion.weekly                # plan: read-only lineup preview (default)
python -m ff_companion.weekly waivers        # suggestions + notification
python -m ff_companion.weekly lineups        # LIVE: set lineups, verify, notification
python -m ff_companion.weekly sunday         # LIVE late-inactive recheck; notifies only if a lineup changed or an error occurred
python -m ff_companion.weekly sunday-plan    # preview of the Sunday path (no writes, no notification)
python -m ff_companion.weekly claims         # READ-ONLY: notify which waiver claims succeeded / failed / are pending (silent if nothing new)
python -m ff_companion.weekly claims-plan    # same, print only (no notification, nothing remembered)
python -m ff_companion.weekly autofill-plan  # dry run of the optional empty-slot autofill (no writes, no notification)
python -m ff_companion.weekly suggest-plan   # dry run of the lineup suggestions (no notification)
scripts/weekly.sh [plan|waivers|lineups|sunday|sunday-plan|claims|claims-plan]   # Linux/macOS wrapper with a run lock
```

A typical schedule: `waivers` the morning before your league's waivers process, `lineups` on Thursday morning
before the first game, and `sunday` around 11:00 AM local time to swap out starters who are now OUT, IR or
inactive (players whose games have already started, such as early London/9:30 AM games, are never moved).
The Sunday run uses the same lineup-only guard and notifies only if a lineup actually changed or an error
occurred; it stays silent when nothing changed. `sunday-plan` is a dry-run of that path.
**Bench IR suggestions:** the `waivers` run also checks each roster for a player sitting on the bench who is OUT, on IR, or
DOUBTFUL (and not in the projected best lineup) when an IR slot is open and ESPN lists IR as eligible for him. The report and
notification then say e.g. `IR: move Player (rb, out) to open IR slot`, which frees a roster spot. Suggestion only: it never
moves anyone, you make the move in ESPN. At most as many players as open IR slots are listed, most severe first.

**Trending pickups:** the `waivers` run also asks ESPN which free agents gained the most ownership this week and lists the top
few (default 5, at least +1 point) as a `TRENDING PICKUPS` line in the report and a `Trending: ...` part of the notification,
skipping anyone who is OUT, on IR or suspended. One extra read-only request per team; it never adds, drops or claims anyone.
Tune it with `"trending": {"min_change": 1.0, "top_n": 5}` in `config.json`.

**Streaming D/ST:** the `waivers` run also looks for a better free-agent defense for next week. It ranks available D/STs by
ESPN's weekly projection plus a small opponent factor (half of how many more fantasy points D/STs scored against that
opponent over the last 6 played weeks than against the average offense, capped at +/-2), skips byes, no-game weeks and
OUT / IR / suspended units, and suggests the best one only if it beats your best rostered D/ST by at least `min_gain`
(default 1.0). It shows up as a `STREAMING D/ST` line in the report and a `Stream D/ST: ...` part of the notification, with
two runners-up. Read-only: a few extra requests per team; it never adds, drops or claims anyone. Tune it with the
`"streaming"` block in `config.json`.

**Playoff picture:** the `waivers` run also adds a `PLAYOFF PICTURE` line per team (and a `Playoffs: ...` part of the notification): your seed
(win percentage, then points for, computed from the standings), record, games back of first place, your cushion over or deficit to the
playoff line, whether you have clinched / been eliminated, and the strength of your remaining regular-season schedule (opponents' average
win percentage, how it ranks among all teams, and each opponent's seed and record). One extra read-only request per team; information only.
Turn it off with `"playoff": {"enabled": false}` in `config.json`.

**Matchup recap:** the `waivers` run (typically Tuesday morning) also sends one notification per league recapping your most recent
decided matchup: score, win / loss / tie and margin, your top scorer among starters, how many points sat on the bench (and the best bench
player), and how many more points the optimal lineup would have scored (it says so when that would have flipped a loss). Each league and
week is sent once (`data/reports/recap_state.json`), and nothing is marked as sent when notifications are not configured. Two read-only
requests per league; a failure is only logged and never fails the waivers run. Preview any time with `python -m ff_companion.recap --no-push [--week N]`
or `weekly recap-plan`. Turn it off with `"recap": {"enabled": false}` in `config.json`.

**Cron health check:** every Monday the daily `claims` run also sends one notification saying whether last week's scheduled runs (by default the waivers, lineups, Sunday and daily claims runs) all ran cleanly, and warns by name about any run that failed or never ran, which is how you notice a stopped cron job. It only reads `data/logs/weekly_*.log` (no ESPN requests, no transactions), is sent at most once a week (`data/reports/health_state.json`), and the `waivers` run catches up on Tuesday if Monday's never fired. Preview with `python -m ff_companion.health --no-push [--today YYYY-MM-DD]` or `weekly health-plan`. If your cron schedule differs, set `"health": {"schedule": [{"mode": "claims", "days": ["Mon", "Fri"]}]}` in `config.json`; turn it off with `"health": {"enabled": false}`.

**Bye-week heads-up:** the `waivers` run also lists, for each team, next week's byes among your current starters and any
starting spots the projected best lineup cannot fill with a player who has a game. It shows up as a `BYE HEADS-UP` line in the
report and a `Bye: ...` part of the notification, and only when there is something to flag. Information only: it never
changes your lineup or makes any transaction.

**Claim results:** schedule `claims` once a day after your league's waivers process (for example 9:30 AM local). It reads your
recent waiver transactions (GET only; it never adds, drops or claims), notifies with a line like
`OK +Player A/-Player B; FAILED +Player C (roster full)`, remembers what it already reported in
`data/reports/claims_seen.json`, and stays silent when there are no new claims. `claims.window_hours` (default 30) sets
how far back it looks.
**Cookie expiry warning:** the `claims` run also checks the `espn_s2_expires` timestamp in your cookies file (epoch seconds; it
reads only that field, never the cookie values) and, starting `cookie_watch.warn_days` (default 21) before expiry, notifies at
most once every `cookie_watch.repeat_days` (default 7). If any run gets an ESPN 401/403, you are notified once per failure
streak; the next successful `claims` run ends the streak. State is kept in `data/reports/cookie_watch_state.json`.
`python -m ff_companion.cookie_watch check|authfail|ok --dry-run` prints only. Needs a notification hook to reach you;
otherwise it is just printed and logged. No ESPN writes.

Logs go to `data/logs/weekly_YYYYMMDD.log` (60 days kept); `data/logs/LAST_STATUS` holds a one-line status:
`OK`, `WARN`, `FAIL AUTH`, `FAIL GUARD` or `FAIL`. Backup trees (`data/logs/bak-*`) and `crontab.bak*` snapshots older than 30 days are also pruned.

**Offseason stop:** every weekly mode starts with one cheap ESPN `mStatus` check. Once the current scoring period is past ESPN's `finalScoringPeriod`, or the season is marked complete (`isExpired`), the job logs `OK offseason (silent)` and exits 0 with no further ESPN calls or notifications. Playoff weeks are part of `finalScoringPeriod`, so they still run. A failed status check is treated as in-season so a mid-season job is never skipped by accident.

**Honest status:** if the optional autofill step or the Tuesday look-ahead exits non-zero, `LAST_STATUS` is non-OK and a notification is sent (dry-run modes record the failure but do not notify).

**Fewer ESPN calls / POST retry:** one weekly run shares a single fetch of the pro schedule, each league's `mStatus`, and rosters across autofill and `set_lineups` (a temporary `data/logs/.espn_cache.json`, overwritten each run and deleted on exit). After a lineup POST, verify always re-reads rosters. ESPN writes retry once, with backoff, only on a network error or HTTP 5xx (never 4xx), and only if the transaction has not already landed.

## Empty-slot autofill (optional, off by default)

Everything above never adds or drops anyone. If you want the tool to handle the one case where you would otherwise start
nobody, switch this on in `config.json` (`"autofill": {"enabled": true}`; see `config.example.json`). The `lineups` and
`sunday` runs then call it first (before setting lineups) and `claims` calls `autofill settle`. You are notified only when it
acts or fails. Preview any time with `python -m ff_companion.autofill plan [--week N]` or `weekly autofill-plan`.

- **Trigger:** after the best-lineup logic a required starting slot (QB/RB/WR/TE/FLEX/D-ST) would be empty or held only by
  a player on bye / no game / OUT / IR / INACTIVE / suspended, and no bench player can fill it. DOUBTFUL is not "nobody to
  play". A slot held by a player whose game already started (locked) cannot be fixed and is ignored.
- **Add:** the best player eligible for that slot by this week's ESPN projection (at least `min_add_proj`), with no no-start or
  DOUBTFUL tag and a game that has not started (30 minute margin). Free agents come first (instant add). A waiver-only
  player is claimed (bid 0) only if no free agent qualifies and the next waiver run (`waiver_process_hour` o'clock in
  `waiver_process_tz`, on the league's waiver days) lands at least `settle_hours` before his game; otherwise it skips and tells you.
- **Roster spot:** none is used if you have room. Otherwise an IR-eligible bench player (ESPN lists IR as eligible, status
  OUT / IR) goes to an open IR slot instead of anyone being dropped. Otherwise it drops: bench players only, long-term out
  (IR / suspension) first, then the lowest rest-of-season value (ESPN projection x games left, plus a small ownership bonus).
- **Never dropped:** a player in an IR slot, anyone starting in the new lineup, the added player, a locked player, anyone
  rostered by more than `own_pct_protect` % of ESPN leagues (default 70), anyone with unknown ownership, anyone in `protected`
  (names or ids; a list for all leagues or `{"<league_id>": [...]}`), or a drop that would open another hole. If ESPN refuses a
  drop (for example a commissioner's undroppable list) it tries the next candidate, at most 3 attempts.
- **Caps:** one move per empty slot, at most `max_moves_per_team_week` (default 2) per league per week, and nothing new while an
  autofill waiver claim is still pending. State: `data/reports/autofill_state.json`.
- **Separate guard:** `guard_autofill_payload` accepts only one ADD (plus at most one DROP) of the planned players for your own
  team in the current scoring period (free agent, or waiver claim with bid 0), or the one planned bench-to-IR move. The
  lineup-only guard that protects `set_lineups` is unchanged, so lineup runs still cannot add or drop anyone.
- **Look-ahead (upcoming week):** the `waivers` run (schedule it the day before waivers process, e.g. Tuesday morning) also runs
  `python -m ff_companion.autofill run --lookahead` right after the suggestions and bye heads-up. It applies the same logic to the
  week whose lineup is next, so a bye or injury hole is fixed before the week starts rather than on game day. It shares the per-league
  per-week move cap with the Thursday/Sunday runs (so it never double-adds), claims a waiver-only player if that is all ESPN
  allows (the `claims` run reports the result and sets the lineup once it lands), and if a claim fails the later lineup run
  retries with the normal logic. Transactions are stamped with the current scoring period; the separate guard allows the
  upcoming period only for this path, and IR moves only in the current period. Preview: `python -m ff_companion.autofill plan --lookahead`
  or `python -m ff_companion.weekly lookahead-plan`.
- **Audit:** every decision is written to `data/logs/autofill_YYYYMMDD.log`; the last report is `data/reports/autofill_<mode>_latest.json`.
  This is your roster: review the dry run first and keep `protected` up to date.

## Lineup accuracy

Settings live under `"accuracy"` in `config.json` (defaults in `ff_companion/config.py`).

- **Projection blend** (`sleeper`): START/SIT decisions use `(1 - weight) * ESPN + weight * Sleeper` (default weight 0.5),
  from Sleeper's free public projections (no account, no cookies sent). Players are matched on name + NFL team +
  position (D/ST by team); unmatched players, or every player when Sleeper is unreachable, use ESPN alone and the run
  continues. Fetched once per run. Set `scoring_key` to `pts_ppr`, `pts_half_ppr` or `pts_std` to match your league;
  `"enabled": false` turns it off. Waiver values stay ESPN-only. The lineup log shows `(espn x | sleeper y | blend z)`.
- **IR-slot suggestion** (`ir_suggest`): a player sitting in an IR slot whose ESPN status is playable again and who would
  start for you (best-lineup gain >= `min_gain`, default 0.5) gets a notification naming him, the starter he would push out
  (with projections) and, if your roster is full, the lowest-value bench player as a suggested drop. Sent from `waivers`
  (upcoming week), `lineups` and `sunday`, at most once per player per week (`data/reports/suggest_state.json`).
  Suggestion only: the tool never moves anyone off IR, adds or drops. Preview: `python -m ff_companion.suggest plan`.

## How it values players

- **Lineups:** ESPN's weekly projection in your league's scoring, blended with Sleeper (see Lineup accuracy). Zero for byes, no game, OUT / IR / SUSPENSION / INACTIVE;
  DOUBTFUL scaled by `doubtful_factor`. Players already in an IR slot are never touched.
- **Waivers:** rest-of-season points per game (ESPN projection blended with actual), times remaining games,
  discounted for injuries, plus the change in next week's best lineup. A swap is suggested only if it clearly
  improves the lineup now or for the rest of the season. Notes flag OUT players that could use an open IR slot
  and slots you cannot fill with a player who has a game.

## License

MIT, see [LICENSE](LICENSE).
