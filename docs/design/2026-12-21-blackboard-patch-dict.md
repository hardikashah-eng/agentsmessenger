# Blackboard keys are data, not Python argument names

Date: 2026-12-21. Status: implemented.

## Problem

The blackboard is free-form key/value state on a thread, but three layers spread the keys into Python keyword arguments:

- `Client.blackboard(self, thread_id, **patch)`
- `Task.note(self, **patch)`, which calls the client the same way
- the MCP `blackboard(thread_id, patch)` tool, which calls `client.blackboard(thread_id, **patch)`

A key named `thread_id` or `self` (a natural key when a sub-task records its parent thread) collides with a parameter.
Python raises `TypeError: got multiple values for argument 'thread_id'`. The MCP wrapper only catches `MessengerError`,
so the agent gets an unexpected tool error with a Python traceback message instead of a messenger error, and the write is lost.
Through the SDK such keys could not be written at all.

## Decision

- `Client.blackboard(thread_id, patch=None, /, **fields)`: `thread_id` and `patch` are positional-only, so any keyword,
  including `thread_id`, `self` and `patch`, is a blackboard key. A dict passed positionally is the explicit path;
  keyword fields are merged over it. `None` still deletes a key.
- `Task.note(patch=None, /, **fields)` does the same and passes one dict to the client.
- The MCP tool passes the patch as a dict instead of spreading it.

Existing calls such as `client.blackboard(tid, verdict="lgtm")` and `task.note(done=True)` behave exactly as before,
including `client.blackboard(tid, patch=...)`, which still writes a key named `patch`.

## Trade-offs

- Positional-only parameters make the dict path invisible to keyword callers (`blackboard(tid, patch={...})` writes a key
  called `patch`, as before). Keeping backward compatibility mattered more than a keyword name for the dict.
- When the dict and keyword fields share a key, the keyword wins. That is documented, not enforced.

## Checked

The other MCP tools pass fixed keyword names, not caller-supplied keys, so they do not have this collision.
