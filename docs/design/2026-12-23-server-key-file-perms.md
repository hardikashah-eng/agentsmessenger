# Server key file: owner-only from creation, never replaced

Status: proposed (draft PR) · Date: 2026-12-23 · Type: bug fix (security)

## Problem

`ServerSigner(key_file=...)` (`amsg serve --server-key`) makes the server's Ed25519 key on first start. It did:

1. `Path.write_text(key)`: the file is created with the process umask, usually `0644`, and the key is written.
2. `Path.chmod(0o600)`, with any `OSError` ignored.

Between 1 and 2 any local user can open the file and read the key; a file handle opened in that window keeps
working after the chmod. Where chmod fails, the key stays world-readable for good and nothing says so. Whoever
holds the key can forge the server countersignatures that `GET /v1/keys` tells clients to trust.

Two smaller faults sit in the same lines:

- Two server processes starting together both see no file, and the second overwrites the first one's key. The
  first keeps signing with a key that is gone after a restart, so its messages stop verifying.
- A process that finds the file just created but not yet written reads an empty key and silently signs with a
  throwaway one.

## Change

`signing._load_or_create_key(path)`:

- Creates the file with `os.open(path, O_WRONLY | O_CREAT | O_EXCL, 0o600)` and writes the key through that
  descriptor. The mode applies at creation, so the key is never on disk readable by others, and no chmod is
  needed.
- `O_EXCL` makes creation atomic. If the file already exists (a restart, or another process won the race), it
  reads that key instead of writing one.
- `_read_key` re-reads an empty file for up to a second (20 × 50 ms), for the moment between another process
  creating the file and writing it.

`ServerSigner.__init__` calls it; `AMSG_SERVER_KEY` and the explicit argument still win, as before.

## Trade-offs and assumptions

- An existing key file with loose permissions (made by an earlier version) is left as it is: changing the mode
  of a file the operator may manage on purpose is a separate decision. A follow-up could warn at start when
  the file is readable by others.
- `O_EXCL` does not follow a symlink at the key path: a dangling symlink now fails at start (reading it raises)
  instead of creating the symlink's target. That is the safer outcome for a secret.
- A file that stays empty still yields a throwaway key, as before, but only after a one-second wait. Failing
  loudly would be better and is left as a follow-up, since it changes start-up behaviour.
- On Windows the mode argument only controls the read-only flag; behaviour there is unchanged.

## Tests

`tests/test_server_key_file.py`: the key is never on disk readable by others (spy on chmod), the key stays
private where chmod fails, a restart reuses the key, a second process starting at once keeps the first one's
key (bus level: a countersigned message still verifies after a restart), and a file still being written is
waited for. The four that cover the faults fail on main.
