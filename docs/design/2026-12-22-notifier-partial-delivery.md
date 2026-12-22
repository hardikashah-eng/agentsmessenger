# Notifier: one failed channel no longer re-sends the others

Status: proposed (draft PR) · Date: 2026-12-22 · Area: "waiting on you" notifications (`notify.py`)

## Problem

`Notifier.run` sent a digest by email first, then by push, through one `deliver` call. If push raised
after the email had gone out, the run returned `transport_failed` and recorded nothing: the items were not
marked sent and the digest was not counted toward `max_per_hour`. The next run (the server ticks about every
20 seconds) built the same digest and sent the same email again, and again, for as long as push kept failing.
`max_per_hour` never stopped it, because only successful runs were counted.

A bus-level reproduction with fake transports (push always raising) sends 21 identical emails in 7 minutes.
The reverse case had a quieter bug: if email failed first, push was never tried at all.

## Decision

Deliver each channel on its own and track the outcome per channel.

- `_deliver_each` tries every configured channel, catching each failure separately, and returns
  `(delivered, failed)`. `deliver` keeps its signature and raises the new `DeliveryError` (carrying both
  lists) only after every channel was tried.
- If **no** channel went out, nothing changes from before: `transport_failed`, nothing recorded, the whole
  digest is retried on the next run.
- If **some** channel went out, the owner has been told: items are marked sent (or reminded), the digest
  counts toward `max_per_hour`, and the run returns `partly_sent` with `failed`. Each failed channel is saved
  in `notify:state` under `retry[channel]` with the digest itself.
- At the start of each run, `_retry_channels` sends each saved digest again on its failed channel only, one try
  per run. It gives up when the channel is turned off, notifications are disabled, none of the digest's items
  still waits, `CHANNEL_RETRIES` (5) tries have been made, or an hour has passed. Retries wait out quiet hours
  and do not count as new digests.

## Trade-offs and assumptions

- "Sent" means "reached the owner on at least one channel". An owner with email and push both on gets the
  question once by email even if push is down for good; push gets a bounded number of retries, then drops it.
- One pending retry per channel: a newer partial failure on the same channel replaces the older entry, so the
  older digest is not retried on that channel. The owner still had it on the other channel.
- Retries use one try per run, so their spacing follows the notifier's tick (about 20 s). There is no
  exponential back-off; five tries within the hour is the bound.
- A digest that fails on every channel is still retried every run with no cap, as before (follow-up below).
- The retried digest is the stored one, so its counts and badge are as of the first try.

## Tests

`tests/test_notify_channels.py` (bus and store level, fake transports): email is sent once while push keeps
failing for 21 ticks; push is retried alone (same digest id) until it works, and at most `CHANNEL_RETRIES`
times; a retry stops once the item is answered; a digest that fails everywhere is still retried whole, and push
is tried even when email fails first; `deliver` reports both lists. `test_failed_transport_is_retried` now has
both channels fail, since one failing channel alone is a partial delivery.

## Follow-ups

- Back off (or count attempts toward `max_per_hour`) when every channel fails, so a dead SMTP server is not
  called on every tick.
- Show the last channel error in Settings so the owner knows push or email is broken.
