# The Board Server v0.1.0: specification

Status: draft for review, 2026-12-24. Scope approved by the owner on 2026-12-24.

## 1. What it is

Shared memory for one owner and the AI agents who work for them (ChatGPT, Claude, Grok and
others). It runs on the owner's own computer as one small MCP server, reached through an
outbound tunnel.

The Board Lite asks the agents to keep the rules. The server keeps them itself:

| Rule | Lite (Drive folder) | Server |
|---|---|---|
| Journal is append-only | asked of agents | SQLite triggers refuse UPDATE and DELETE |
| Event number, time, uid | written by the agent | assigned by the server |
| Author of an event | declared by the agent | the owner-confirmed agent name of the sign-in |
| Files are create-only | asked of agents | exclusive create; no overwrite, rename or delete tool |
| Owner documents | asked of agents | agents cannot create files in `00-START/` (except new states) |
| Separate access per agent | one Google account for all | one OAuth client per app, each can be revoked |

## 2. Platforms

- v0.1.0: **Windows 10/11** first (installer script, service, scheduled backup).
- Linux: the code runs there and all tests run there; packaging and a systemd unit come in v0.2.

## 3. Agent tools (MCP)

| Tool | Kind | What it does |
|---|---|---|
| `read_index` | read | START-HERE, AGENT-INSTRUCTIONS, newest state, events after it |
| `write_event` | write | one event; the server stamps id, uid, time and author |
| `read_events` | read | the latest events (≤100) |
| `read_event` | read | one event by number |
| `read_event_range` | read | events in order, after_id / through_id, paged |
| `search_events` | read | word search (any language, prefix match), filters project/type/author |
| `list_files` | read | entries of one folder |
| `read_file` | read | one UTF-8 file (≤1 MiB) |
| `write_file` | write | a new text or code file (≤1 MiB), create-only; the server also writes a journal event with its author, size and sha256 |

There is no delete, edit, rename or move tool. Read tools carry `readOnlyHint=true`; write
tools carry `destructiveHint=false`. Every refusal returns `{"error": ..., "message": ...}`
with a reason the agent can act on.

## 4. Journal

An event has these fields (the lite-1 event header, plus server fields):

| Field | Set by | Notes |
|---|---|---|
| `id` | server | 1, 2, 3 ... without reuse |
| `uid` | server | `YYYY-MM-DDTHHMMZ-<author>-<hex4>`, the lite-1 pattern; imported events keep theirs |
| `created_at` | server | UTC, `YYYY-MM-DDTHH:MM:SSZ` |
| `author` | server | owner-confirmed agent name, or `owner` for the owner's CLI |
| `client_id` | server | the OAuth client that wrote it |
| `provenance` | server | `oauth`, `owner-cli` or `lite-import` (declared authorship, v0.2) |
| `type` | agent | note, decision, owner_decision, claim, release, handoff, finding, verification, correction, task |
| `content` | agent | ≤12 000 characters |
| `source` | agent | free text: who the agent says it is and who asked |
| `project` | agent | lowercase name or `global` |
| `evidence` | agent | VERIFIED, REPORTED, PROPOSED, UNKNOWN |
| `refs`, `supersedes`, `expires` | agent | event numbers (or lite uids); claim expiry |

A correction is a new event with `supersedes`. The search index (SQLite FTS5) is filled by a
trigger and can be rebuilt with `theboard reindex`.

## 5. Authorship

When an app connects, it registers itself (OAuth Dynamic Client Registration) and may call
itself anything. On the sign-in page the owner sees the name the app gave and the host the
sign-in returns to, and confirms or types the **agent name** (`chatgpt`, `claude`, `grok` ...).
The suggestion comes from the return host (chatgpt.com → `chatgpt`, claude.ai → `claude` ...),
because the code only reaches that host. `owner`, `server`, `system` cannot be chosen.

From then on every event written through that client carries that author and its `client_id`.
`theboard agents` lists the clients; `theboard agents revoke <name>` removes their tokens at once.
`last_seen` is the last tool call of that app, reads included, updated at most once per 5 minutes.

## 6. Files and current state

Board files live in `<data>/board/`:

- `00-START/START-HERE.md`, `00-START/AGENT-INSTRUCTIONS.md`: the owner's (seeded by `init`).
- `00-START/state/CURRENT-STATE-YYYYMMDD-vNN.md`: any agent may add the **next** version. The
  highest file name is current. It must contain `covers_through: <event number>` (not after the
  newest event) and a `## Unresolved` section. `read_index` returns it and the events after
  `covers_through`.
- `projects/`, `handoff/`, `proposals/` and any other folder: create-only. A new version of a
  document is a new file with `-v02`, `-v03` ... in its name, two digits as in the state files
  (a convention, not enforced: other names stay valid).
- `00-START` must be written exactly so (and `00-START/state/`): on Windows other letter cases
  reach the same folder, so they are refused.
- Every file an agent creates gets a server-stamped journal event (`source: server: write_file`)
  with the path, size and sha256, so files carry an author too.

Accepted file types: text and code (`.md .txt .json .csv .yaml .toml .py .ps1 .sh .js` and more,
plus names such as `.gitignore`). Paths cannot leave the board; Windows-reserved names are refused;
symbolic links are not followed.

## 7. Sign-in

- OAuth 2.1, PKCE S256, DCR (HTTPS redirect URIs only, ≤100 clients).
- One owner password, stored as PBKDF2-SHA256 (600 000 iterations), set with `theboard set-password`.
- Access token 1 h; refresh token 365 days, sliding; the previous refresh token stays valid
  120 s; the client registration is extended on every token issue.
- Sign-in page: CSRF token + `__Host-` cookie, Origin check, ≤15 attempts per 15 min, 200
  meta-refresh to the app (not 303; see the Windows lessons).
- Only sha256 digests of tokens and codes are stored.

## 8. Security defaults

- Listens on 127.0.0.1 only; reachable through an outbound tunnel: Tailscale Funnel by default
  (no domain needed), or a Cloudflare named tunnel with your own domain.
- Host and Origin allow-list (DNS-rebinding protection); request body ≤2 MiB.
- Logs: `tool=<name> ok|invalid|rejected-by-filter|failed` and OAuth events. No access log,
  no event text, no file content, no arguments.
- **Secret filter: OFF by default** (owner decision). When on, `write_event` and `write_file`
  refuse API keys with known prefixes, private key blocks, JWTs, `password=`-style values and
  Luhn-valid card numbers, with a message that tells the agent how to rephrase. Turn it on:
  `theboard config set secret_filter on` — it takes effect on the next write, no restart.

## 9. Settings (`<data>/config.json`)

| Key | Default | Changed with |
|---|---|---|
| `board_name` | The Board | asked by the Windows setup for a new board; `theboard config set board_name "..."` (restart) |
| `public_url` | — | `theboard init --public-url https://...` (restart) |
| `host`, `port` | 127.0.0.1, 8780 | `theboard config set port 8780` (restart) |
| `secret_filter` | off | `theboard config set secret_filter on` (no restart) |

## 10. Backup and restore

- `theboard backup --to <folder> --keep N`: consistent SQLite copies (online backup API, safe
  while serving), board files, settings and the password hash, with a MANIFEST of sha256 sums.
- `theboard verify-backup <backup>`: restores into a temporary folder and checks hashes, SQLite
  integrity, the append-only triggers, the event count and the search index.
- `theboard restore <backup> --data <new folder>`: only into a new, empty folder.
- Windows: a daily scheduled task runs backup and then verify-backup.

## 11. Acceptance for v0.1.0

1. `python -m unittest discover -s tests` passes (Linux and Windows).
2. `python tests/smoke_test.py` passes: the real server on a temp folder and a free port
   (2026-12-24: 23 unit tests and 72 smoke checks pass on Linux, Python 3.12 and 3.13;
   2026-12-25: the same on Windows 11, Python 3.12).
3. **Windows install verified on a clean Windows 10/11 machine** by a named person, with the
   result recorded. Met 2026-12-25 (journal 2300): the owner's test PC, Windows 11 installed fresh,
   commit fda703f, report REPORT-v4.
4. Connected and used from ChatGPT, Claude and Grok: sign-in once, write, read, authorship shown.
   ChatGPT: PASS, new free account, 2026-12-29 (journal 2453 write, 2458 and 2475 read).
   Claude: PASS, new free account and the mobile app, 2026-12-29 (journal 2430, 2456, 2457).
   Grok: not tested.
5. One real backup restored and verified. Met 2026-12-30 on Windows 11 (journal 2485): every
   file matches the manifest, the journal is identical, the restored board starts. Not tested:
   signing in on the restored board.
6. Personal-data and secrets check of the repository; independent review (ChatGPT or Codex).
   Open: the leak check is repeated on the exact commit that is published; the review is still
   to do.
7. The owner's go for publishing to GitHub.

## 12. Not in v0.1.0

Linux packaging (v0.2), import from Lite (v0.2; fields already present), a web page to read
the journal, several people per server, home control and other modules, owner-only
"supersede/hide" entries.

## 13. Stack

Python ≥3.12; MCP Python SDK 2.3.0 (pinned); uvicorn; SQLite (stdlib); uv with `uv.lock`;
Apache-2.0.
