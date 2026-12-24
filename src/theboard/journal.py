"""The journal: an append-only list of events in SQLite.

Rules the server enforces (not just asks for):
- events are only added; SQLite triggers refuse UPDATE and DELETE on the table;
- the server assigns the number (id 1, 2, 3 ...), the uid and the time;
- the author is stamped by the server from the agent's sign-in, never taken from
  the text the agent sends; `source` is the agent's own free-text description;
- a correction is a new event with `supersedes` pointing at the old one.

Event fields follow the Lite format (lite-1), so a Lite board can be imported later
(v0.2) with its uids kept and the author marked as declared (provenance lite-import).
"""
import json
import re
import secrets
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

EVENT_TYPES = ("note", "decision", "owner_decision", "claim", "release", "handoff",
               "finding", "verification", "correction", "task")
EVIDENCE = ("VERIFIED", "REPORTED", "PROPOSED", "UNKNOWN")
MAX_CONTENT = 12_000
MAX_SOURCE = 200
PROJECT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
AGENT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
UID_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{4}Z-[a-z0-9-]+-[0-9a-f]{4}$")
PROVENANCE = ("oauth", "owner-cli", "lite-import")

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uid         TEXT UNIQUE,
    created_at  TEXT NOT NULL,
    type        TEXT NOT NULL,
    project     TEXT NOT NULL,
    author      TEXT NOT NULL,
    client_id   TEXT,
    provenance  TEXT NOT NULL,
    source      TEXT NOT NULL,
    evidence    TEXT NOT NULL,
    refs        TEXT NOT NULL DEFAULT '[]',
    supersedes  INTEGER,
    expires     TEXT,
    content     TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'the journal is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'the journal is append-only'); END;
"""

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
    content, source, project, type, content='events', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS events_fts_add AFTER INSERT ON events BEGIN
    INSERT INTO events_fts(rowid, content, source, project, type)
    VALUES (new.id, new.content, new.source, new.project, new.type);
END;
"""

COLUMNS = ("id", "uid", "created_at", "type", "project", "author", "client_id", "provenance",
           "source", "evidence", "refs", "supersedes", "expires", "content")


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _one_line(text, limit):
    return " ".join(str(text or "").split())[:limit]


class Journal:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        with closing(self._db()) as db, db:
            db.executescript(SCHEMA)
            try:
                db.executescript(FTS_SCHEMA)
                self.fts = True
            except sqlite3.OperationalError:
                self.fts = False  # SQLite without FTS5: search falls back to a scan

    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _row(row, full=True):
        event = {k: row[k] for k in COLUMNS if k in row.keys()}
        event["refs"] = json.loads(event.get("refs") or "[]")
        if not full:
            text = event.pop("content", "")
            event["preview"] = text[:300]
        return event

    # ---------- writing ----------
    def append(self, *, author, provenance, content, type="note", project="global", source="",
               evidence="REPORTED", refs=None, supersedes=None, expires=None, client_id=None,
               uid=None, created_at=None):
        """Add one event and return it. Raises ValueError with a clear reason."""
        if not AGENT_RE.match(author or ""):
            raise ValueError("author must be a short lowercase agent name")
        if provenance not in PROVENANCE:
            raise ValueError("unknown provenance")
        content = str(content or "").strip()
        if not content:
            raise ValueError("content is empty; write the event text in 'content'")
        if len(content) > MAX_CONTENT:
            raise ValueError(f"content is {len(content)} characters; the limit is {MAX_CONTENT}. "
                             "Split it into two events, or put the long text in a file and refer to it.")
        if type not in EVENT_TYPES:
            raise ValueError(f"type {type!r} is not allowed; use one of: {', '.join(EVENT_TYPES)}")
        project = str(project or "global").strip().lower()
        if not PROJECT_RE.match(project):
            raise ValueError("project must be lowercase letters, digits and dashes, e.g. 'global' or 'home-solar'")
        evidence = str(evidence or "REPORTED").strip().upper()
        if evidence not in EVIDENCE:
            raise ValueError(f"evidence must be one of: {', '.join(EVIDENCE)}")
        source = _one_line(source, MAX_SOURCE) or author
        refs = self._clean_refs(refs)
        if supersedes is not None:
            supersedes = int(supersedes)
        if expires is not None:
            expires = _one_line(expires, 40) or None
        if uid is not None and not UID_RE.match(uid):
            raise ValueError("uid does not match the lite-1 pattern")
        with self.lock, closing(self._db()) as db, db:
            if supersedes is not None and not db.execute(
                    "SELECT 1 FROM events WHERE id=?", (supersedes,)).fetchone():
                raise ValueError(f"supersedes: event {supersedes} does not exist")
            created_at = created_at or utc_now()
            if uid is None:
                minute = created_at[:16].replace(":", "")  # 2026-12-24T0435
                uid = f"{minute}Z-{author}-{secrets.token_hex(2)}"
                while db.execute("SELECT 1 FROM events WHERE uid=?", (uid,)).fetchone():
                    uid = f"{minute}Z-{author}-{secrets.token_hex(2)}"
            cur = db.execute(
                "INSERT INTO events (uid, created_at, type, project, author, client_id, provenance, "
                "source, evidence, refs, supersedes, expires, content) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (uid, created_at, type, project, author, client_id, provenance, source, evidence,
                 json.dumps(refs), supersedes, expires, content))
            row = db.execute("SELECT * FROM events WHERE id=?", (cur.lastrowid,)).fetchone()
        return self._row(row)

    @staticmethod
    def _clean_refs(refs):
        if refs in (None, ""):
            return []
        if isinstance(refs, (int, str)):
            refs = [refs]
        out = []
        for r in list(refs)[:50]:
            r = str(r).strip().lstrip("#")
            if r.isdigit():
                out.append(int(r))
            elif UID_RE.match(r):
                out.append(r)
            else:
                raise ValueError(f"refs: {r!r} is neither an event number nor a uid")
        return out

    # ---------- reading ----------
    def get(self, event_id):
        with closing(self._db()) as db:
            row = db.execute("SELECT * FROM events WHERE id=?", (int(event_id),)).fetchone()
        if not row:
            raise ValueError(f"there is no event {event_id}")
        return self._row(row)

    def recent(self, limit=20):
        limit = max(1, min(int(limit or 20), 100))
        with closing(self._db()) as db:
            rows = db.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._row(r) for r in reversed(rows)]

    def range(self, after_id=0, through_id=None, limit=50):
        limit = max(1, min(int(limit or 50), 100))
        sql, args = "SELECT * FROM events WHERE id>?", [int(after_id or 0)]
        if through_id is not None:
            sql += " AND id<=?"
            args.append(int(through_id))
        with closing(self._db()) as db:
            rows = db.execute(sql + " ORDER BY id LIMIT ?", (*args, limit + 1)).fetchall()
        events = [self._row(r) for r in rows[:limit]]
        return {"events": events, "has_more": len(rows) > limit,
                "next_after_id": events[-1]["id"] if events else int(after_id or 0)}

    def last_id(self):
        with closing(self._db()) as db:
            return db.execute("SELECT coalesce(max(id), 0) FROM events").fetchone()[0]

    def search(self, query, project=None, type=None, author=None, limit=10):
        limit = max(1, min(int(limit or 10), 50))
        words = re.findall(r"\w+", query or "", flags=re.UNICODE)[:12]
        if not words:
            raise ValueError("query needs at least one word")
        filters, args = [], []
        for col, value in (("project", project), ("type", type), ("author", author)):
            if value:
                filters.append(f"e.{col}=?")
                args.append(value)
        where = "".join(" AND " + f for f in filters)
        with closing(self._db()) as db:
            rows = []
            if self.fts:
                match = " AND ".join('"' + w.replace('"', "") + '"*' for w in words)
                rows = db.execute(
                    "SELECT e.* FROM events_fts f JOIN events e ON e.id=f.rowid "
                    "WHERE events_fts MATCH ?" + where + " ORDER BY e.id DESC LIMIT ?",
                    (match, *args, limit)).fetchall()
            if not rows:
                # Fallback: Unicode case folding in Python (SQLite LIKE folds ASCII only).
                wanted = [w.casefold() for w in words]
                plain_where = " WHERE 1=1" + where.replace("e.", "")
                found = []
                for r in db.execute("SELECT * FROM events" + plain_where + " ORDER BY id DESC", args):
                    hay = f"{r['content']} {r['source']} {r['project']} {r['type']}".casefold()
                    if all(w in hay for w in wanted):
                        found.append(r)
                        if len(found) >= limit:
                            break
                rows = found
        return [self._row(r, full=False) for r in rows]

    def reindex(self):
        """Rebuild the search index from the events table (after a restore, or if in doubt)."""
        if not self.fts:
            return 0
        with self.lock, closing(self._db()) as db, db:
            db.execute("INSERT INTO events_fts(events_fts) VALUES('rebuild')")
            return db.execute("SELECT count(*) FROM events").fetchone()[0]
