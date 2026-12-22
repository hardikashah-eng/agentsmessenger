# Codex setup: one valid config entry for any agent name

Status: proposed (draft PR) · Date: 2026-12-22

## Problem

`amsg add --kind codex` (and the viewer's "Add agent" form) appends an MCP server entry to
`~/.codex/config.toml`. The table header was built from the agent's name as is:

    [mcp_servers.agents-messenger-codex-5.2]

Agent names may contain dots (`slug("Codex 5.2")` is `codex-5.2`, and the card's name pattern allows `.`).
In a TOML table header a dot separates keys, so the entry above parses as server `agents-messenger-codex-5`
with a sub-table `2` that holds `command`, `args` and `env`. Codex then sees a server with no command, and
the agent never connects. The env values were also written between bare double quotes, so a `"` or `\` in
the messenger URL produced invalid TOML.

## Change

- `onboard.codex_server_name(name)` maps the agent name to a bare TOML key: every run of characters other
  than letters, digits, `-` and `_` becomes `-` (`codex-5.2` becomes `agents-messenger-codex-5-2`). Names
  that were already bare keys keep the same server name, so existing configs and docs stay valid.
- Env values are written with `json.dumps`, whose escapes (`\"`, `\\`, `\uXXXX`, `\n`) are valid in TOML
  basic strings.

Only the Codex plan changes. Claude Code, Claude Desktop and the Gemini CLI take the server name as a
command argument or a JSON key, where a dot is fine.

## Trade-offs and assumptions

- Mapping instead of quoting the key (`[mcp_servers."agents-messenger-codex-5.2"]`): a quoted key is valid
  TOML, but we assume (not checked against Codex here) that Codex expects server names made of letters,
  digits, `-` and `_`, as its `codex mcp add` command suggests. A bare key works either way.
- Two agent names that differ only in punctuation (`codex-5.2`, `codex-5-2`) map to the same Codex server
  name. Both would rarely be added to one Codex install; the second entry would then repeat a table.

## Not changed (follow-ups)

- Re-running `amsg add --kind codex` with the same name (for example against a fresh database) still
  appends a second table with the same header, which TOML rejects. Fixing that means replacing the old
  block in place, which `apply()` doesn't do for appended files today.
