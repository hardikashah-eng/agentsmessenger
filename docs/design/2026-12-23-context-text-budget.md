# Context packs: clip long text, not only large payloads

## Problem

`context(thread_id, max_tokens)` promises a pack that fits `max_tokens` (the MCP `context` tool asks for
2,000 by default). `fit_to_budget` shrinks a pack in steps, and every clipping step looked only at the
payload: a message was clipped only when its payload was over 50 tokens. Agents often write a result or a
request as prose with a small payload (the MCP `post` and `request` tools make the payload optional), so
those messages were never clipped. Old recent messages were dropped instead, but the latest results and
open requests, which the pack always keeps, stayed at full length.

On main, three results of 16,000 characters of text each, asked for with `max_tokens=2000`, gave a pack
of about 12,800 tokens, more than six times the budget.

## Change

`bus.py` only:

- `_clippable(env)`: a message can be clipped when its payload is large (as before) or its text is
  longer than 200 characters plus the `...` mark, so clipping never makes a text longer.
- `_clip(env)` stubs the payload only when it is large and cuts the text only when it is long. A small
  payload stays whole: it is cheap, and it is the part other agents act on.
- Step 1 (recent messages) sorts by payload plus text size and uses `_clippable`, so a long prose
  message is clipped before old messages are dropped. Step 3 (latest results, open requests) uses
  `_clippable` too.

Nothing else moves: the summary and the open requests themselves are still always kept, and the order
of the steps is unchanged.

## Trade-offs and assumptions

- `omitted["clipped_payloads"]` now also counts messages whose text was cut. The key name is kept so
  existing readers don't break; a separate counter would be clearer but changes the response shape.
- A message clipped only for its text has `Delivery.clipped = true` but a whole payload, so
  `payload._clipped` is not a reliable "was clipped" flag on its own; `clipped` (recent) and the `...`
  ending are. The field's description already says "payload/text replaced".
- Text is cut at 200 characters, the length the old `_clip` already used.

## Limits

- A pack can still exceed `max_tokens` when the summary or the number of open requests alone is too
  large; that was already the case and is out of scope.
