# Quote the `amsg a2a-proxy` command we hand the owner

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

When the owner adds a remote A2A agent (viewer onboarding, quick add, or `amsg add --kind a2a`), the
messenger shows a command to paste into a terminal:

    amsg a2a-proxy <remote link> --name <name> --url <messenger>

The remote link went in unquoted. A2A links often carry a query string, and a shell reads it as syntax:

- `https://agents.example.com/a2a?tenant=acme&v=1` — bash cuts at `&`, runs the proxy in the background
  against `...?tenant=acme`, and drops `--name` and `--url` (so the proxy registers under the card's name,
  against the default messenger address). zsh, the macOS default, refuses the line with
  `no matches found` (its default `nomatch` option) because of the unquoted `?`.
- `;` runs the rest as a second command; spaces split the link; `$VAR` expands; `'` leaves an open quote.

The command is the only setup step for an A2A agent, so a link like this cannot be added by pasting.
The other setup commands (Claude Code, Gemini CLI) already join their argv with `shlex.quote`; this one
was the odd one out, in two copies (`server.py` onboarding and `wizard.py`).

## Change

- `onboard.a2a_proxy_command(remote_url, *, url, name=None)` builds the argv and joins it with
  `shlex.quote`, the same way the other setup commands are built.
- `server.py` (`/v1/observe/onboard`, which quick add also goes through) and `wizard.run_add` use it.

`shlex.quote` leaves words made only of `[A-Za-z0-9_@%+=:,./-]` alone, so plain links print exactly as
before and the existing tests that pin `amsg a2a-proxy https://example.com/a2a ...` still hold.

## Tests

`tests/test_a2a_proxy_command_quoting.py` (fails on main):

- the command splits back (`shlex.split`) into the same argv for links with `?&`, `;`, spaces, `$` and `'`;
- `amsg add --kind a2a` prints a line that a real `bash` runs as one `amsg` call with the right arguments;
- the onboarding endpoint returns a command whose argv carries the whole link (needs FastAPI; runs in CI);
- plain links read the same as before.

## Trade-offs and assumptions

- Quoting targets POSIX shells (bash, zsh, sh). Windows `cmd.exe` doesn't understand single quotes; the
  old unquoted line was broken there too for links with `&`. A PowerShell/cmd variant is a follow-up.
- No validation of the link itself: the proxy already fetches and checks the Agent Card when it starts.
