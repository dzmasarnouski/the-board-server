"""MCP tools. There is no delete or edit tool, on purpose.

Logging rule: only `tool=<name> ok|rejected-by-filter|invalid|failed` lines are written.
Event text, file content and arguments never reach the log.
"""
import logging
from typing import Optional

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.types import ToolAnnotations

from . import guard
from .journal import EVENT_TYPES, EVIDENCE, PROJECT_RE

log = logging.getLogger("theboard")

READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)

NO_SECRETS = (" Never write passwords, tokens, API keys, card or bank numbers or one-time codes: "
              "nothing on the board can be removed later.")


class NotSignedIn(Exception):
    pass


def _run(name, fn, *args, **kwargs):
    try:
        result = fn(*args, **kwargs)
        log.info("tool=%s ok", name)
        return result
    except guard.Rejected as e:
        log.info("tool=%s rejected-by-filter", name)
        return {"error": "rejected", "message": str(e)}
    except NotSignedIn:
        log.info("tool=%s no-agent", name)
        return {"error": "not_signed_in", "message": "This connection has no confirmed agent name. "
                "Ask the owner to connect the app again."}
    except (ValueError, TypeError) as e:
        log.info("tool=%s invalid", name)
        return {"error": "invalid", "message": str(e)}
    except Exception as e:  # noqa: BLE001 - never leak content into logs
        log.error("tool=%s failed (%s)", name, type(e).__name__)
        return {"error": "internal", "message": "Internal server error. Try again later; if it repeats, tell the owner."}


def register(mcp, board):
    """board: an object with .journal, .files, .config, .agent_for(client_id)."""

    def _call(name, fn, *args, **kwargs):
        # last_seen for `theboard agents` on every call, reads too (journal 2475). Never blocks the tool.
        try:
            token = get_access_token()
            if token:
                board.seen(token.client_id)
        except Exception as e:  # noqa: BLE001
            log.warning("last_seen not updated (%s)", type(e).__name__)
        return _run(name, fn, *args, **kwargs)

    def current_agent():
        token = get_access_token()
        agent = board.agent_for(token.client_id) if token else None
        if not agent:
            raise NotSignedIn()
        return agent, token.client_id

    @mcp.tool(annotations=READ)
    def read_index(max_events: int = 50) -> dict:
        """Call this FIRST in every session and read it to the end before you act.
        Returns the owner's START-HERE and AGENT-INSTRUCTIONS, the newest current state, and the
        journal events written after that state (oldest first). If has_more is true, continue with
        read_event_range(after_id=next_after_id)."""
        def run():
            return board.index(max_events)
        return _call("read_index", run)

    @mcp.tool(annotations=WRITE, description=(
        "Add ONE event to the shared journal. The server sets its number, uid, time and author (your "
        "confirmed agent name); you cannot edit or delete it later. "
        f"type: one of {', '.join(EVENT_TYPES)}. "
        "content: the event text, plain language, at most 12000 characters. "
        "source: who you are and who asked, in words, e.g. 'Claude (claude.ai), task from owner'. "
        "project: a lowercase project name or 'global'. "
        f"evidence: {', '.join(EVIDENCE)} (VERIFIED = you checked it yourself in this session). "
        "refs: event numbers this one relates to. supersedes: the event number this one corrects. "
        "expires: UTC time when a claim lapses, e.g. 2026-12-31T18:00Z." + NO_SECRETS))
    def write_event(content: str, type: str = "note", source: str = "", project: str = "global",
                    evidence: str = "REPORTED", refs: Optional[list[int]] = None,
                    supersedes: Optional[int] = None, expires: Optional[str] = None) -> dict:
        def run():
            agent, client_id = current_agent()
            guard.check(board.config.get("secret_filter"), content, source)
            event = board.journal.append(author=agent, client_id=client_id, provenance="oauth",
                                         content=content, type=type, source=source, project=project,
                                         evidence=evidence, refs=refs, supersedes=supersedes, expires=expires)
            return {"id": event["id"], "uid": event["uid"], "created_at": event["created_at"],
                    "author": event["author"]}
        return _call("write_event", run)

    @mcp.tool(annotations=READ)
    def read_events(limit: int = 20) -> dict:
        """Read the most recent journal events (default 20, at most 100), oldest first."""
        return _call("read_events", lambda: {"events": board.journal.recent(limit)})

    @mcp.tool(annotations=READ)
    def read_event(event_id: int) -> dict:
        """Read one journal event in full by its number."""
        return _call("read_event", board.journal.get, event_id)

    @mcp.tool(annotations=READ)
    def read_event_range(after_id: int = 0, through_id: Optional[int] = None, limit: int = 50) -> dict:
        """Read events in order: numbers after after_id (exclusive) up to through_id (inclusive).
        Continue with after_id=next_after_id while has_more is true."""
        return _call("read_event_range", board.journal.range, after_id, through_id, limit)

    @mcp.tool(annotations=READ)
    def search_events(query: str, project: str = "", type: str = "", author: str = "", limit: int = 10) -> dict:
        """Search the journal by words (any language; word beginnings match), newest first.
        Optional filters: project, type, author. Returns previews; use read_event for the full text."""
        return _call("search_events", lambda: {"results": board.journal.search(
            query, project or None, type or None, author or None, limit)})

    @mcp.tool(annotations=READ)
    def list_files(folder: str = "") -> dict:
        """List files and folders directly inside a board folder ('' = the top level)."""
        return _call("list_files", lambda: {"folder": folder, "entries": board.files.list(folder)})

    @mcp.tool(annotations=READ)
    def read_file(path: str) -> dict:
        """Read one UTF-8 text file from the board (at most 1 MiB); path as shown by list_files."""
        return _call("read_file", lambda: {"path": path, "content": board.files.read(path)})

    @mcp.tool(annotations=WRITE, description=(
        "Create a NEW text or code file on the board, e.g. 'projects/solar/plan-v01.md'. Existing files "
        "are never overwritten: a new version is a new file with -v02, -v03 ... in its name. At most 1 MiB. "
        "00-START/ belongs to the owner, except new current-state versions in "
        "00-START/state/CURRENT-STATE-YYYYMMDD-vNN.md (they need 'covers_through: <event number>' and a "
        "'## Unresolved' section). The server records the new file in the journal (author, size, sha256); add your own event if the file needs explaining." + NO_SECRETS))
    def write_file(path: str, content: str) -> dict:
        def run():
            agent, client_id = current_agent()
            guard.check(board.config.get("secret_filter"), path, content)
            done = board.files.write(path, content, latest_event_id=board.journal.last_id())
            # Every file gets a server-stamped journal record: who created it, size and hash.
            parts = done["path"].split("/")
            project = parts[1].lower() if len(parts) > 2 and parts[0] == "projects" else "global"
            if not PROJECT_RE.match(project):
                project = "global"
            event = board.journal.append(
                author=agent, client_id=client_id, provenance="oauth", type="note", project=project,
                source="server: write_file", evidence="VERIFIED",
                content=f"File created: {done['path']} ({done['bytes']} bytes, sha256 {done['sha256']})")
            return {**done, "event_id": event["id"]}
        return _call("write_file", run)
