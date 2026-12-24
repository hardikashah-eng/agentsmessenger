"""`amsg add`: add an agent by answering a few questions."""

from __future__ import annotations

import argparse
import getpass
import shutil
import subprocess
import sys
from typing import Any, Callable

from .client import Client, MessengerError
from .onboard import cloud_setup, KINDS, SKILLS, apply, card, setup, slug
from .signing import generate_keypair

DEFAULT_SKILLS = {"claude-code": ["coding"], "codex": ["coding"], "claude-desktop": ["writing", "research"],
                  "claude-bot": ["general"], "openai-bot": ["general"], "muse": ["research", "writing"],
                  "dots": ["research", "writing"], "remote-mcp": ["general"],
                  "gemini-cli": ["coding"], "gemini-bot": ["general"], "gemini": ["research", "writing"]}


def _pick(raw: str, keys: list[str]) -> str | None:
    """The option a typed number names, or None. `str.isdigit()` also passes superscripts ('²') that `int()`
    rejects, and `int()` refuses a string past Python's digit limit, so anything it can't read names nothing."""
    if not raw.isdecimal():
        return None
    try:
        n = int(raw)
    except ValueError:  # longer than sys.get_int_max_str_digits()
        return None
    return keys[n - 1] if 0 < n <= len(keys) else None


def _choose(prompt: str, options: dict[str, dict[str, Any]], ask: Callable[[str], str]) -> str:
    keys = list(options)
    print(prompt)
    for i, k in enumerate(keys, 1):
        print(f"  {i}. {options[k]['label']}")
    while True:
        raw = ask("Choose a number: ").strip()
        picked = _pick(raw, keys)
        if picked is not None:
            return picked
        if raw in options:
            return raw


def _choose_many(prompt: str, options: dict[str, dict[str, Any]], default: list[str], ask: Callable[[str], str]) -> list[str]:
    keys = list(options)
    print(prompt)
    for i, k in enumerate(keys, 1):
        print(f"  {i}. {options[k]['label']}")
    raw = ask(f"Numbers separated by commas [{', '.join(str(keys.index(d) + 1) for d in default)}]: ").strip()
    if not raw:
        return default
    picked = [k for k in (_pick(x, keys) for x in raw.replace(" ", "").split(",")) if k is not None]
    return list(dict.fromkeys(picked)) or default  # "1,1" picks the skill once


def _yes(prompt: str, default: bool, ask: Callable[[str], str]) -> bool:
    raw = ask(f"{prompt} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    return default if not raw else raw.startswith("y")


def run_add(a: argparse.Namespace, ask: Callable[[str], str] = input) -> int:  # pylint: disable=too-many-branches,too-many-statements
    interactive = sys.stdin.isatty() and not a.yes
    print("Add an agent to Agents Messenger\n")
    if getattr(a, "what", None) and not _quick(a):
        return 1
    kind = a.kind or _choose("What kind of agent is it?", KINDS, ask)

    if kind == "a2a":
        remote = a.remote or ask("The remote agent's URL: ").strip()
        name = f" --name {slug(a.name)}" if a.name else ""
        print("\nRun this (it reads the remote agent's card, registers it, and forwards work to it):\n")
        print(f"  amsg a2a-proxy {remote}{name} --url {a.url}\n")
        return 0

    name = slug(a.name or (ask(f"Give it a short name [my-{kind}]: ").strip() if interactive else "") or f"my-{kind}")
    skills = a.skill or (_choose_many("What is it good at?", SKILLS, DEFAULT_SKILLS[kind], ask) if interactive
                         else DEFAULT_SKILLS[kind])
    review = a.review
    if review is None:
        default = KINDS[kind].get("reviews", KINDS[kind]["always_on"])
        review = _yes("Can it check other agents' work? (every result is checked by a different agent)", default, ask) \
            if interactive else default
    token = a.observer_token or getpass.getpass("Observer token (printed by `amsg serve`): ")

    cloud = bool(KINDS[kind].get("cloud"))
    priv, pub = (None, None) if cloud else generate_keypair()
    c = card(name, kind, skills, can_review=review, cost_hint_usd=a.cost, public_key=pub)
    client = Client(a.url, token)
    try:
        out = client.register(**c)
    except MessengerError as e:
        print(f"\nCould not register {name}: {e}", file=sys.stderr)
        if e.status == 401:
            print("Check the observer token, and that `amsg serve` is running at " + a.url, file=sys.stderr)
        return 1
    except OSError as e:
        print(f"\nCould not reach the messenger at {a.url}: {e}. Is `amsg serve` running?", file=sys.stderr)
        return 1

    url = (a.public_url or a.url).rstrip("/") if cloud else a.url
    if cloud:
        # A one-time connect link inside the prompt: the agent fetches its own token.
        try:
            code = Client(a.url, token)._req("POST", f"/v1/observe/agents/{name}/pair")["code"]  # pylint: disable=protected-access
        except (MessengerError, OSError) as e:
            # The agent is already registered; say so, so a re-run doesn't hit "name taken" without explanation.
            print(f"\n{name} is registered, but its connect link could not be made: {e}", file=sys.stderr)
            print(f"Ask for a new one with POST {a.url.rstrip('/')}/v1/observe/agents/{name}/pair (observer token).",
                  file=sys.stderr)
            return 1
        plan = cloud_setup(kind, url=url, name=name, pairing_code=code)
    else:
        plan = setup(kind, url=url, name=name, token=out["token"], private_key=priv, caps=c["capabilities"], agent_card=c)
    print(f"\n✓ {name} joined. It offers: {', '.join(c['capabilities'])}." +
          (" It checks in on a schedule, so the router holds work for it for up to an hour." if cloud
           else " Its messages are signed."))
    print("  The router sends it matching work" + (" and asks it to check others' results." if review else "."))
    print(f"\n{plan['title']}:")
    for step in plan["steps"]:
        print(f"  - {step}")
    if cloud:
        print(f"\nMCP address: {plan['mcp_url']}")
        print(f"\n{'Prompt for Muse' if kind == 'muse' else 'Instruction for the agent'} (its connect link works once, "
              f"for 15 minutes):\n\n{plan['snippet']}\n")
        return 0
    _finish(plan, kind, a, interactive, ask)
    return 0


def _quick(a: argparse.Namespace) -> bool:
    """`amsg add <link or name>`: fill in the kind, name and skills from what was typed. Flags still win."""
    from . import quick_add  # pylint: disable=import-outside-toplevel  # only this path needs it

    try:
        taken = {x["name"] for x in Client(a.url, a.observer_token).find()} if a.observer_token else set()
    except (MessengerError, OSError):
        taken = set()  # the registration step reports connection problems
    found = quick_add.resolve(a.what, taken=taken, fetch=lambda u: quick_add.fetch_card(u, allow_private=True))
    if not found["ok"]:
        print(found["message"], file=sys.stderr)
        print("For example: " + ", ".join(f"amsg add {t!r}" for t in found["try"]), file=sys.stderr)
        return False
    print(f"Found: {found['summary']}. {found['note']}\n")
    a.kind = a.kind or found["kind"]
    a.name = a.name or found["name"]
    a.skill = a.skill or found["skills"]
    a.remote = a.remote or found.get("remote_url")
    return True


def _finish(plan: dict[str, Any], kind: str, a: argparse.Namespace, interactive: bool, ask: Callable[[str], str]) -> None:
    if a.print_only:
        for key in ("command", "snippet"):
            if plan.get(key):
                print("\n" + plan[key])
        return
    if kind == "claude-code":
        if shutil.which("claude") and (a.yes or (interactive and _yes("Run it now?", True, ask))):
            done = subprocess.run(plan["argv"], check=False)
            print("✓ Claude Code is connected." if done.returncode == 0 else "That didn't work; run the command above.")
        else:
            print("\n" + plan["command"])
        return
    if kind == "gemini-cli" and shutil.which("gemini") and (a.yes or (interactive and _yes("Run it now?", True, ask))):
        if subprocess.run(plan["argv"], check=False).returncode == 0:
            print("✓ The Gemini CLI is connected.")
            return
        print("That didn't work; writing the settings file instead.")
        a.yes = True  # the answer to "Run it now?" covers the fallback
    files = [v["path"] for k, v in plan.items() if k in ("merge_json", "append_file", "write_file")]
    if a.yes or (interactive and _yes(f"Make these changes for you ({', '.join(files)})?", True, ask)):
        for line in apply(plan):
            print(f"✓ {line}")
        if plan.get("command") and kind.endswith("-bot"):
            print(f"\nStart it with:\n  {plan['command']}")
    else:
        if plan.get("credentials"):
            print("\nTo run the bot without the saved credentials file, set AMSG_TOKEN and AMSG_SIGNING_KEY:")
            print(f"  AMSG_TOKEN={plan['credentials']['token']}\n  AMSG_SIGNING_KEY={plan['credentials']['private_key']}")
        print("\n" + (plan.get("snippet") or plan.get("command") or plan.get("write_file", {}).get("content", "")))
