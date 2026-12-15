# Recurring tasks: "every weekday at 8, summarize my inbox"

Status: proposed (draft PR) · Date: 2026-12-12 · Roadmap: Month 1, "recurring work and schedules"

## Problem

Agents Messenger only does work when the owner types a task. The 3-month plan names the gap directly:
"little reason to open it every day yet". Personal agent work is mostly routine (a morning inbox
summary, a weekly report, a Friday expense check), and today the owner has to remember to ask each time.

## Goal and competitive gap

The repo's goal is that one owner can hand work to many agents and get it done with little effort.
Recurring work gives agents something to do every day without being asked.

| Product | Recurring work | Gap this closes |
|---|---|---|
| Multica ([README](https://github.com/multica-ai/multica)) | "Autopilots" run standups, audits and reports on a cron schedule, for coding agents | Same idea for any kind of work and any vendor's agent, written in plain words |
| LangGraph Platform ([cron jobs](https://docs.langchain.com/langgraph-platform/cron-jobs)) | Cron expressions, interpreted in UTC only, for one deployed graph | Plain language and the owner's own time zone; daylight-saving safe |
| GitHub Agent HQ ([announcement](https://github.blog/news-insights/company-news/welcome-home-agents/)) | Assign and track coding agents; no recurring non-code work | Recurring tasks that the router hands to the best agent and a reviewer checks |

## Goals

- Owner writes a schedule in plain words ("every weekday at 8am", "every monday and thursday at 17:30",
  "every 2 hours", "every month on the 1st at 9am") or five-field cron, in their own time zone.
- Each due run is sent exactly like a typed task: routed, reviewed, shown on the home page.
- Safe by default: at most every 5 minutes; skip a run while the previous one is still going;
  runs missed while the server was down collapse into one; a restart never sends the same run twice.
- Clear errors an average person can act on ("Use a number of minutes that divides an hour evenly").
- Works offline: no external scheduler, no new dependency (zoneinfo is in the standard library).

## Non-goals

- Agents creating schedules for themselves (later, with a per-agent quota).
- Calendars, one-off reminders at a date ("next Tuesday"), and end dates.
- Delivery to the phone; that is the separate "waiting on you" notifications work.

## Design

### Rules

Every schedule compiles to a `Rule`: sets of minutes, hours, days of the month, months and weekdays,
the same model as cron. Plain words are just another way to build it:

| Input | Rule |
|---|---|
| `every weekday at 8am` | minute 0, hour 8, Monday-Friday |
| `every mon, wed & fri at 9` | minute 0, hour 9, Mon/Wed/Fri |
| `every day at 8am and 5pm` | minute 0, hours 8 and 17 |
| `every 15 minutes` | minutes 0/15/30/45, every hour |
| `every 2 hours` | minute 0, hours 0, 2, ..., 22 |
| `every month on the 1st and 15th at 9am` | days 1 and 15, minute 0, hour 9 |
| `30 8 * * 1-5` | cron, with Sunday as 0 or 7 and the usual day-of-month OR day-of-week rule |

`describe()` reads a rule back ("Every weekday at 8:00 AM") so the owner sees how it was understood
before saving. `next_after(rule, after, tz)` walks local calendar days in the schedule's time zone and
returns the first matching wall-clock time after `after`, in UTC. Walking wall-clock times (not adding
24 hours) keeps 8:00 at 8:00 across daylight-saving changes. A time that doesn't exist on a
spring-forward day (2:30) runs once, an hour later; a repeated time on a fall-back day runs once.

### Scheduler

```mermaid
flowchart LR
  UI[Home page: Repeat a task] -->|POST /v1/observe/schedules| API
  API --> S[Scheduler]
  S -->|one row per schedule| DB[(settings table)]
  T[Server ticker, every 2 s] -->|safe_tick| S
  S -->|due: bus.send request, idempotency key schedule:id:due| B[Bus + router]
  B --> A[Best agent] --> R[Reviewer] --> H[Home page: In progress / Done]
```

- Schedules are stored as JSON rows in the existing `settings` table (key `schedule:<id>`), so there
  is no schema migration. Two small store helpers were added: `settings_with_prefix` (a literal prefix
  match, not `LIKE`, so `_` and `%` aren't wildcards) and `delete_setting`.
- `Scheduler.tick(now)` runs under the bus's state lock. For each due schedule it sends one request
  with `payload.schedule = {id, when, due, run}` and the idempotency key `schedule:<id>:<due time>`,
  then sets `next_run_at` to the first run after *now*. So a server that was down for six hourly runs
  sends one, not six, and a crash between sending and saving can't send the same run twice.
- Overlap: with `skip_if_running` (default on), a run is skipped while the previous run's thread is
  still live, and the skip is shown ("The previous run was still going").
- No agent can take it: the schedule records "None of your agents could take it" and keeps going.
- Pause stops runs; resume picks the next future time and never replays the paused period.
  "Run now" sends once without changing the schedule.

### Interfaces

| Method | Path | What it does |
|---|---|---|
| GET | `/v1/observe/schedules` | list, soonest first, with `next_run_local` |
| POST | `/v1/observe/schedules` | `{task, when, tz?, prefer?, skip_if_running?}` → 201 |
| POST | `/v1/observe/schedules/preview` | `{when, tz?}` → description and next five runs; sends nothing |
| POST | `/v1/observe/schedules/{id}/pause` · `/resume` · `/run` | change or run one |
| DELETE | `/v1/observe/schedules/{id}` | stop repeating it |

All are observer-only (token or the owner's signed-in cookie with the CSRF header). The default time
zone is `AMSG_TIMEZONE` or UTC; the home page sends the browser's time zone.

The home page gets a **Repeating tasks** card with a "Repeat a task" dialog that previews the schedule
as the owner types ("Every weekday at 8:00 AM (America/Los_Angeles). Next: Mon Dec 14, 8:00 AM · ...").

## Alternatives considered

- **A cron library (croniter, APScheduler):** a new dependency for a few dozen lines, and neither reads
  plain language. Rejected.
- **A new `schedules` table:** cleaner queries, but a schema change for at most 200 rows. The settings
  table is enough; moving later is a straightforward migration.
- **Fixed intervals from creation time ("every 7 minutes"):** drift and surprise; only intervals that
  divide an hour or a day are accepted, and cron covers the rest.
- **Catching up every missed run:** floods agents after downtime. One catch-up run matches what people
  expect from "every morning".

## Testing

`tests/test_schedules.py` (39 tests): plain-language and cron parsing, every error message, `describe`,
time zones and both daylight-saving transitions, the day-of-month/day-of-week OR rule, due runs reaching
the router with schedule metadata, missed-run collapse, overlap skip and opt-out, no-agent handling,
pause/resume/run-now/delete, no duplicate after a restart (idempotency), the observer API with auth and
404s, the `AMSG_TIMEZONE` default, and the literal prefix match.

## Risks and follow-ups

- The ticker is in-process; with several server replicas each would tick. The idempotency key prevents
  duplicate sends, but a leader lock belongs with the Postgres move (Phase 2).
- A schedule's task text is the owner's own words, so it is trusted the same as a typed task.
- Follow-ups: agent-created schedules with quotas; end dates and "next Tuesday" one-offs; a weekly
  summary of what each schedule produced; send "waiting on you" notifications for scheduled runs.

Also in this PR: `onboard.py` no longer passes a `Path` as the default to `os.environ.get`; Pylint 3.11+
flags it (W1508) and it is why the Pylint workflow on main currently fails.
