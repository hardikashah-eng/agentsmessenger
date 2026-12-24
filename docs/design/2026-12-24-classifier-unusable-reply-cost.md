# A classifier reply the planner can't use still counts toward the spending cap

Date: 2026-12-24. Status: implemented.

## Problem

The planner records each classifier call's cost toward the messenger's daily spending cap. When the call fails it
records `ClassifierError.cost_usd`. `HttpClassifier.classify` already sets that cost for a timeout ("it may still be
billed") and for a reply that isn't the JSON asked for. But `HttpClassifier._read` raised these errors with no cost:

- `refused`: an Anthropic reply with `stop_reason: "refusal"`
- `bad_response`: an OpenAI-compatible reply with null content (a refusal or a tool call), or a body missing the expected fields
- `response_too_large`: a body over `MAX_RESPONSE_BYTES`

The provider reached the model in each case and usually bills it. Both providers report token usage on a refusal. So these
calls were recorded as $0, and a request that makes the model refuse could run the classifier again and again without
counting toward the cap.

## Decision

`_read` now takes the input-token estimate and attaches a cost to every error it raises:

- If the reply is JSON with a `usage` object, use the token counts the provider reported (`input_tokens`/`output_tokens`
  or `prompt_tokens`/`completion_tokens`). A count that is missing, negative or a bool falls back as below.
- Otherwise charge the input estimate and no output, the same as a timeout.

The successful path, the parse-failure path and the transport errors are unchanged.

## Trade-offs

- A 200 reply that isn't the provider's own (a proxy's HTML page) is now charged the input estimate, though it may not have
  been billed. That over-counts a little. Over-counting errs toward the cap. Under-counting let calls bypass it.
- When a refusal reports no usage, output tokens count as zero. The model may have produced a few tokens, but there is no
  reliable estimate for text that wasn't returned.

## Checked

- `HTTPError` (4xx/5xx) still records nothing. Most such errors aren't billed. This change doesn't touch that choice.
