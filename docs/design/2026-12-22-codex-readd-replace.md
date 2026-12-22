# Codex setup: adding the same agent again replaces its entry

Status: proposed (draft PR) · Date: 2026-12-22

## Problem

`amsg add --kind codex` (and the `amsg` wizard, which calls the same `onboard.apply()`) appends an MCP
server table to `~/.codex/config.toml`:

    [mcp_servers.agents-messenger-me]
    command = "amsg"
    args = ["mcp"]
    env = { AMSG_URL = "...", AMSG_TOKEN = "...", AMSG_SIGNING_KEY = "..." }

Running it again with the same name (to get a new token, after a fresh database, or after a failed first
try) appended a second table with the same header. TOML forbids defining a table twice, so the whole file
stops parsing, and Codex loses every MCP server in it, not only this one. The old block also held a token
that no longer works.

## Change

`onboard.apply()` handles `append_file` plans for `.toml` files like this: it reads the table headers in
the new content, and if the file already defines any of them, it removes those tables (and their sub-tables,
such as `[mcp_servers.agents-messenger-me.env]`) and writes the file back with the new block at the end. The
old file is kept as `config.toml.bak`, as `merge_json` already does for JSON configs. When nothing matches, it
appends as before. The setup plan itself is unchanged, so the viewer's copy-paste snippet is unchanged.

## Trade-offs and assumptions

- A line-based scan, not a TOML parser: `tomllib` is read-only and only on Python 3.11+, and the package
  takes no new dependency. A header is a line that is only `[name]` or `[[name]]` (spaces and a trailing
  comment allowed). A line inside a multi-line string or a multi-line array that looks exactly like that
  would end the block early. The messenger's own block never has one.
- Replacing moves the entry to the end of the file and drops a hand-made comment inside the old block.
- Quoted keys are compared as written: `[mcp_servers."agents-messenger-me"]` is not matched to the bare form.
- The change lives in `apply()`, not in the Codex plan in `setup()`, so it does not overlap the open PR that
  changes how the Codex server name is built (#109). After #109, an agent whose name has a dot gets a new
  server name, so a table written before #109 under the old dotted name is left as it is.
