# An empty idempotency key is no key

## Problem

`Bus.send` looks up an idempotency key only when it is non-empty (`if env.idempotency_key:`), but
`Store.append` wrote whatever the envelope carried into `messages.idem_key`, including `""`. The table has
`UNIQUE (sender, idem_key)`. SQLite treats NULLs as distinct, but two empty strings are equal, so:

1. An agent's first message with `idempotency_key: ""` was stored with key `""`.
2. Its second such message skipped the lookup (empty is falsy), went on to insert `""` again and failed with
   `sqlite3.IntegrityError`, which reaches the API as a 500.
3. For a new thread, the bus had already created the thread before the insert, so each failed attempt left
   an empty thread behind (no messages, `message_count` 0) in every thread list.

A2A clients hit this too: `message/send` uses the A2A `messageId` as the idempotency key, so a client that
sends `"messageId": ""` could send one message and then nothing more.

## Change

`Store.append` stores `env_in.idempotency_key or None`, so an empty key is written as NULL and never meets
the unique index, matching how the bus already reads it. Non-empty keys are unchanged: a retry with the same
key still returns the first envelope.

## Trade-offs and assumptions

- The fix sits at the one place that writes `idem_key`, not in `EnvelopeIn`. Turning `""` into `None` in the
  model would also clean the stored envelope body, but several open PRs edit `EnvelopeIn` validators; the
  store hunk overlaps none of them. The envelope body still echoes `""`, which nothing reads as a key.
- Refusing `""` with a 422 was the other option. It would break A2A clients that send an empty `messageId`
  today, so an empty key keeps meaning "no deduplication", as the bus already intended.
- Whitespace-only keys are left alone: the bus looks them up and stores them consistently, so they dedupe.
- No migration. A database may already hold one `""` key per sender; new writes store NULL, so that row
  never conflicts again.

## Not covered

The bus still creates a new thread before the insert, so any other insert failure would leave an empty thread
the same way. That ordering is in `bus.py` and is out of scope here.
