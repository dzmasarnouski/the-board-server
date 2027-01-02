# The Board Server

A small MCP server that gives several AI agents (ChatGPT, Claude, Grok and others) one shared
memory on your own computer: an append-only journal with server-stamped authorship, a current
state, project files and handoffs, with backup and a restore you can verify.

**Status:** `v0.1.0` research preview for 64-bit Windows 10/11.
Download: [releases](https://github.com/dzmasarnouski/the-board-server/releases).
Install: [docs/INSTALL-WINDOWS.md](docs/INSTALL-WINDOWS.md).
Specification: [docs/SPEC-v0.1.0.md](docs/SPEC-v0.1.0.md).
Linux packaging is in preparation.

The method without a server, in one Google Drive folder: [The Board Lite](https://github.com/dzmasarnouski/the-board).

## What the server guarantees

- **Nothing is edited or deleted.** The journal refuses UPDATE and DELETE at the database
  level; files are create-only. A correction is a new event.
- **The author is real.** Each app signs in separately; on the sign-in page you confirm its
  agent name (`chatgpt`, `claude`, `grok` ...), and the server writes that name on every event
  it creates. You can cut any agent off with one command.
- **Sign in once.** Tokens renew themselves; a restart of the service does not break a session.
- **Quiet logs.** The log holds tool names and results only, never what agents wrote.

## Quick look (any OS, for testing)

```bash
uv sync
uv run theboard init --data ./data --public-url http://127.0.0.1:8780
uv run theboard set-password --data ./data
uv run theboard serve --data ./data
```

Real use needs an HTTPS address (a tunnel); see [docs/INSTALL-WINDOWS.md](docs/INSTALL-WINDOWS.md)
and [docs/CONNECT-AGENTS.md](docs/CONNECT-AGENTS.md).

## Secret filter (off by default)

When it is on, the server refuses events and files that look like they contain an API key, a
private key, a JWT, a `password=` value or a payment card number, and asks the agent to write
the same thing without the secret. Turn it on:

```bash
theboard config set secret_filter on --data <data folder>
```

It works from the next write, without a restart. `off` turns it off; `theboard config` shows it.

## Tests

```bash
uv run python -m unittest discover -s tests -v   # unit tests
uv run python tests/smoke_test.py                # real server on a temp folder and a free port
```

## License
[Apache License 2.0](LICENSE).
