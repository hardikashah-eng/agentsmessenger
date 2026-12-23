# Reference payments agent: reject NaN and infinite amounts

Date: 2026-12-24
Scope: `examples/agents/payments.py` (`payment.pay`, simulated, approval-gated)

## Problem

`pay` parsed the amount with `float(payload["amount"])` and guarded it with `if amount <= 0`.
Two kinds of input slip past that guard:

- **NaN.** Every comparison with NaN is False, so `float("nan") <= 0` is False. A payload of
  `{"amount": "nan"}` (valid, strict JSON: the amount is a string) passes.
- **Infinity.** `float("inf")`, `float("Infinity")` and `float("1e999")` are all `inf`, which is > 0.

Reproduced on main with an offline stand-in for `Agent.connect` and an observer that approves:

- the human is asked `Pay nan USD to City Utilities?` / `Pay inf USD to City Utilities?`;
- once approved, the ledger line is written with `json.dumps`, which emits the bare tokens `NaN` and
  `Infinity`. Those are not JSON: strict readers (JavaScript's `JSON.parse`, Go, `jq`, Python with
  `parse_constant` set to reject them) fail on the line, so one bad request breaks every reader of the
  ledger file;
- the result payload carries the same value back over the bus.

The example is the human-in-the-loop pattern people copy into real payment agents, where the same
guard would put a non-number in front of an approver and into the books.

## Change

```python
if not math.isfinite(amount) or amount <= 0:
    raise ValueError("amount must be a positive, finite number")
```

The check runs before `task.confirm`, so the human is never asked about a non-number and nothing is
written to the ledger. The error reaches the requester as the usual `error` reply
(`ValueError: amount must be a positive, finite number`).

## Tests

`tests/test_payments_example.py` loads the example with `Agent.connect` replaced by an offline stand-in
and `AMSG_LEDGER` pointed at a temp file:

- `nan`, `NaN`, `inf`, `Infinity`, `1e999` (as strings) and float NaN/inf are rejected, the human is not
  asked, and no ledger file is created (fails on main);
- zero, negative and `-inf` amounts are still rejected;
- an approved `84.12` payment is asked about as `Pay 84.12 USD to City Utilities?` and recorded as a
  ledger line that parses as strict JSON.

## Trade-offs and assumptions

- Validation stays in the example rather than the SDK: `Agent`/`Task` do not know what a payload means.
- Booleans (`{"amount": true}` is `1.0`) and sub-cent amounts (`0.004` is shown as `0.00` but recorded as
  `0.004`) are left as they are; see follow-ups.

## Follow-ups

- Reject `bool` amounts and amounts that round to `0.00`, or record the rounded value the human saw.
- Bus side (not verified here: FastAPI is not installed in this environment): a payload holding a float
  NaN/inf may be stored by `json.dumps` and then fail to serialize in a strict JSON response.
