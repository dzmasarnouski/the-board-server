"""Backup and verified restore of one data folder.

`theboard backup --to <folder>` makes <folder>/theboard-backup-<UTC time>/ with:
    journal.sqlite3, oauth/oauth.sqlite3   consistent copies (SQLite online backup API),
                                           safe while the server is running
    oauth/owner-password.json, config.json
    board/...                              all board files
    MANIFEST.json                          sha256 and size of every file above

`theboard verify-backup <backup>` restores it into a temporary folder and checks the
hashes, SQLite integrity, the append-only triggers, event count and the search index.
A backup is only trusted after it has been verified.
"""
import hashlib
import json
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

PREFIX = "theboard-backup-"
SQLITE_FILES = ("journal.sqlite3", "oauth/oauth.sqlite3")
PLAIN_FILES = ("config.json", "oauth/owner-password.json")


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sqlite_copy(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(Path(src).resolve().as_uri() + "?mode=ro", uri=True)) as source, \
            closing(sqlite3.connect(dst)) as target:
        source.backup(target)


def make(data_dir, dest_dir, keep=None):
    data, dest = Path(data_dir), Path(dest_dir)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%SZ")
    out = dest / (PREFIX + stamp)
    tmp = dest / (PREFIX + stamp + ".partial")
    tmp.mkdir(parents=True)
    for rel in SQLITE_FILES:
        if (data / rel).exists():
            _sqlite_copy(data / rel, tmp / rel)
    for rel in PLAIN_FILES:
        if (data / rel).exists():
            (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(data / rel, tmp / rel)
    if (data / "board").is_dir():
        shutil.copytree(data / "board", tmp / "board", symlinks=False,
                        ignore=lambda d, names: [n for n in names if (Path(d) / n).is_symlink()])
    manifest = {"format": "theboard-backup-1", "created_at": stamp, "files": {}}
    for path in sorted(p for p in tmp.rglob("*") if p.is_file()):
        rel = path.relative_to(tmp).as_posix()
        manifest["files"][rel] = {"sha256": _sha256(path), "bytes": path.stat().st_size}
    with closing(sqlite3.connect(tmp / "journal.sqlite3")) as db:
        manifest["events"] = db.execute("SELECT count(*) FROM events").fetchone()[0]
    (tmp / "MANIFEST.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    tmp.rename(out)
    removed = []
    if keep:
        old = sorted(p for p in dest.iterdir() if p.is_dir() and p.name.startswith(PREFIX)
                     and not p.name.endswith(".partial"))
        for p in old[:-int(keep)]:
            shutil.rmtree(p)
            removed.append(p.name)
    return {"backup": str(out), "events": manifest["events"], "files": len(manifest["files"]), "removed": removed}


def verify(backup_dir):
    """Restore into a temporary folder and check it. Returns a report; raises on failure."""
    from .board import Board

    src = Path(backup_dir)
    manifest = json.loads((src / "MANIFEST.json").read_text(encoding="utf-8"))
    problems = []
    with tempfile.TemporaryDirectory(prefix="theboard-verify-") as tmp:
        target = Path(tmp) / "data"
        restore(src, target)
        for rel, meta in manifest["files"].items():
            path = target / rel
            if not path.is_file():
                problems.append(f"missing: {rel}")
            elif _sha256(path) != meta["sha256"]:
                problems.append(f"hash mismatch: {rel}")
        # A damaged journal is a verification failure, reported like the others (not a traceback).
        try:
            with closing(sqlite3.connect(target / "journal.sqlite3")) as db:
                if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    problems.append("journal integrity_check failed")
                count = db.execute("SELECT count(*) FROM events").fetchone()[0]
                if count != manifest["events"]:
                    problems.append(f"event count {count} != manifest {manifest['events']}")
                triggers = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
                if not {"events_no_update", "events_no_delete"} <= triggers:
                    problems.append("append-only triggers missing")
        except sqlite3.DatabaseError as e:
            problems.append(f"journal unreadable: {e}")
        if not problems:
            board = Board(target)
            board.journal.reindex()
            last = board.journal.last_id()
            if last:
                event = board.journal.get(last)
                words = [w for w in event["content"].split() if w.isalnum() and len(w) > 3][:2]
                if words and not any(e["id"] == last for e in board.journal.search(" ".join(words), limit=50)):
                    problems.append("search index does not find the newest event after rebuild")
            state_name, _, _ = board.files.state()
    if problems:
        raise ValueError("backup NOT verified: " + "; ".join(problems))
    return {"backup": str(src), "verified": True, "events": manifest["events"],
            "files": len(manifest["files"]), "state": state_name}


def restore(backup_dir, data_dir):
    """Copy a backup into a NEW, empty data folder (never over an existing board)."""
    src, target = Path(backup_dir), Path(data_dir)
    if target.exists() and any(target.iterdir()):
        raise ValueError(f"{target} is not empty; restore only into a new folder")
    if not (src / "MANIFEST.json").is_file():
        raise ValueError(f"{src} has no MANIFEST.json; is it a theboard backup?")
    shutil.copytree(src, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("MANIFEST.json"))
    return str(target)
