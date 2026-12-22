# Owner password: an overall limit on wrong guesses

## Problem

The owner's password signs in to the home page (`POST /v1/session/login`) and approves
OAuth connections on the consent page (`POST /oauth/authorize`). Both pages throttle wrong
passwords with `Owner.throttled(who)`: at most 10 per 15 minutes from one address.

The address is the first entry of `X-Forwarded-For`, and the caller writes that header. A
guesser who sends a new made-up address with every request is never throttled. On main,
500 wrong guesses from 500 addresses all get 401, never 429. The per-address lists are
also never pruned, so every made-up address stays in memory for as long as the server runs.

A correct guess gives the owner's cookie, which reads the observer token from
`/v1/session/api-key` and acts as the observer everywhere.

## Change

`Owner` keeps a second list of every wrong guess, whatever its address. `throttled` is
true when either limit is reached:

- 10 wrong passwords from one address in 15 minutes (as before);
- 50 wrong passwords from all addresses together in 15 minutes (new).

Each check also drops failures older than 15 minutes, and addresses with none left.

Both pages already call `throttled` before checking a password and `failed` after a wrong
one, so both are covered without changes to them.

## Trade-offs

- While someone is guessing, the owner's own password sign-in is refused too, for up to
  15 minutes after the 50th wrong guess. Signed-in browsers keep working, and the observer
  token, agent tokens and existing OAuth tokens are not affected. A brute force that is
  bounded and noisy is a better failure than one that is unbounded and silent.
- 50 per 15 minutes is about 4,800 guesses a day, enough to stop a dictionary attack on
  an 8-character minimum password but not a reason to allow weak ones.
- The limit lives in process memory, like the per-address one: a restart clears it, and
  several server processes each keep their own count.

## Not changed

- Which address a guess is counted under. Reading the right-most `X-Forwarded-For` entry,
  or `request.client.host` with uvicorn's `FORWARDED_ALLOW_IPS`, depends on how many proxies
  a deployment has (the Docker image trusts `*`, which makes uvicorn take the left-most
  entry too). The overall limit holds whichever address is used, so that is left for later.
