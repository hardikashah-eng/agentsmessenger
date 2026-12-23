# Researcher example: fetch public pages only

Status: proposed (draft PR) · Date: 2026-12-24 · Scope: `examples/agents/researcher.py`

## Problem

The `researcher` reference agent (`web.fetch`) checked only that a URL starts with `http` or `https`,
then called `httpx.get(..., follow_redirects=True)`. Any agent or person who can send it a task could
make it fetch, and hand back the text of:

- services on the machine it runs on (`http://127.0.0.1:...`, `http://localhost/`, `http://[::1]/`);
- cloud instance metadata (`http://169.254.169.254/...`), which can hold credentials;
- anything on the private network (`10.x`, `172.16/12`, `192.168.x`, `100.64/10`, `fd00::/8`);
- any of those through a redirect from a public page, because httpx followed redirects unchecked.

That is a server-side request forgery (SSRF) in an example that people copy into their own agents.

A second, smaller bug sat in the same function: `max_chars` was used as a slice end, so a negative
value (`-5`) returned almost the whole page minus the last five characters instead of failing.

## Change

- `check_public_url(url)` parses the URL, requires `http`/`https` and a host, resolves the host with
  `socket.getaddrinfo`, and refuses it unless **every** address it resolves to is global unicast
  (`ipaddress` `is_global`, not multicast). IPv4-mapped IPv6 (`::ffff:127.0.0.1`) is checked as the IPv4
  address; an IPv6 scope id is dropped before parsing. Numeric spellings (`2130706433`) are caught too,
  because the check runs on what the resolver returns, not on the text of the URL.
- Redirects are no longer followed by httpx. `_get` follows up to five by hand, joining relative
  `Location` headers, and runs `check_public_url` on every hop **before** it is fetched.
- `max_chars` below zero raises `ValueError` before anything is fetched.
- The reported `url` is the last hop that was fetched.

## Trade-offs and assumptions

- **DNS rebinding is narrowed, not closed.** The host is resolved for the check and again by httpx when it
  connects; a name with a very short TTL could answer differently the second time. Pinning the connection
  to the checked address would close it but means rewriting the Host header and TLS SNI by hand, which
  is more than a reference example should carry. Agents that face untrusted callers should run behind an
  egress proxy or firewall that blocks private ranges as well.
- **All addresses must be public.** A name that resolves to one public and one private address is refused,
  because the client may pick either.
- **Five redirects.** httpx's default is 20; five covers normal sites (http→https→www→canonical) and keeps
  a loop short.
- **Proxies.** If the environment sets `HTTP(S)_PROXY`, httpx still sends through the proxy; the check is on
  the target host, which is what the caller controls.
- `is_global` follows the Python version's IANA tables; 3.11, 3.12 and 3.13 agree on every range tested here (3.10 was not available to check).

## Tests

`tests/test_researcher_ssrf.py` loads the example with `Agent.connect` patched out and uses no real
network: a local HTTP server on 127.0.0.1 (must receive no request), literal internal addresses, a
patched `getaddrinfo` for public-looking `*.example` names, and a fake `httpx.get` that follows redirects
the way httpx does when asked to, so the same tests reproduce the bug against the old code.

## Follow-ups

- The response body is read whole before `max_chars` is applied; a stream with a byte cap would bound
  memory on very large pages.
- `examples/agents/summarizer.py` has the same negative-slice pattern for `max_words <= 0`.
