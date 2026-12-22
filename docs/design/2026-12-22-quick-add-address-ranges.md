# Quick add: refuse carrier-grade NAT and cloud metadata addresses the range checks missed

Status: proposed (draft PR) · Date: 2026-12-22 · Area: quick add (`check_target`)

## Problem

Quick add reads an A2A Agent Card from a link the owner pastes. `check_target` resolves the host and
refuses addresses by Python's `ipaddress` flags (`is_private`, `is_loopback`, `is_link_local`, ...). Three
gaps on `main`:

1. **Carrier-grade NAT, 100.64.0.0/10 (RFC 6598).** `ipaddress` calls it neither private nor loopback, so a
   hosted messenger (no private networks) fetched from it. Clouds use this range internally, and Alibaba
   Cloud's instance metadata service sits at 100.100.100.200 in it.
2. **Metadata at addresses no flag catches.** Azure's host agent (168.63.129.16) is a public address; AWS's
   IPv6 metadata endpoint (fd00:ec2::254) is private, so it passed whenever private networks were allowed
   (a messenger on a laptop or a VM in a VPC).
3. **IPv4-mapped IPv6 (`::ffff:a.b.c.d`).** How `ipaddress` flags these differs across Python patch
   releases (3.12.3 flags them all reserved, 3.11/3.13 judge the embedded IPv4), so the same link was
   refused or allowed depending on the interpreter.

A side effect of (1): a local agent on a VPN peer in that range (for example a Tailscale address) was
treated as "the internet", so `http://` to it was refused at home.

## Change

- Unwrap IPv4-mapped IPv6 before any check, so the address judged is the one the socket reaches.
- Refuse a small fixed set of metadata addresses always, like 169.254.169.254 already is.
- Treat 100.64.0.0/10 as local: refused when hosted, allowed (and allowed over http) at home.

## Trade-offs and assumptions

- The metadata list is explicit, not complete. It covers the well-known endpoints that the generic flags
  let through; others reached through link-local are already refused.
- 100.64.0.0/10 counts as local, not as refused outright, so VPN peers still work on a laptop.
- Not done here: DNS rebinding. `check_target` resolves the name, then httpx resolves it again when it
  connects, so a name that answers differently the second time can still reach a refused address. Pinning
  the checked IP (connect to it, keep the name for SNI and Host) needs testing against real httpx, which
  this change didn't have; it is the next follow-up.
