"""Board files: create-only text and code files under <data>/board/.

Layout:
    00-START/START-HERE.md            owner-only (seeded by `theboard init`)
    00-START/AGENT-INSTRUCTIONS.md    owner-only (seeded by `theboard init`)
    00-START/state/CURRENT-STATE-YYYYMMDD-vNN.md   any agent may add the next version
    projects/<project>/...            project documents
    handoff/...                       handoffs between agents
    (any other folder the owner or agents create)

Rules the server enforces:
- create-only: an existing file is never overwritten, renamed or deleted;
- agents cannot create files in 00-START/, except new state versions in 00-START/state/;
- every refusal says why, so the agent can fix the call instead of guessing.
"""
import hashlib
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

MAX_FILE = 1024 * 1024
MAX_LIST = 500
TEXT_SUFFIXES = {
    ".md", ".txt", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".xml", ".html", ".htm", ".css", ".svg", ".log", ".sql",
    ".py", ".ps1", ".psm1", ".sh", ".bat", ".cmd", ".js", ".mjs", ".ts", ".go", ".rs", ".java",
    ".c", ".h", ".cpp", ".cs", ".rb", ".php", ".lua",
}
EXTRA_NAMES = {".gitignore", ".gitattributes", ".editorconfig", ".python-version", "Dockerfile",
               "Makefile", "LICENSE", "NOTICE"}
_WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
                     *(f"lpt{i}" for i in range(1, 10))}
OWNER_FOLDER = "00-START"
STATE_FOLDER = "00-START/state"
STATE_RE = re.compile(r"^CURRENT-STATE-(\d{8})-v(\d{2})\.md$")
COVERS_RE = re.compile(r"^covers_through:\s*#?(\d+)\s*$", re.MULTILINE)


class Files:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / STATE_FOLDER).mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()

    # ---------- paths ----------
    def _parts(self, rel):
        rel = str(rel or "").strip().replace("\\", "/")
        if not rel:
            return []
        if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel) or "\x00" in rel:
            raise ValueError("use a path relative to the board, e.g. 'projects/solar/plan-v01.md'")
        parts = [p for p in rel.split("/") if p not in ("", ".")]
        for p in parts:
            if p == "..":
                raise ValueError("the path cannot leave the board folder ('..' is not allowed)")
            if (p.split(".")[0].lower() in _WINDOWS_RESERVED or re.search(r'[<>:"|?*\x00-\x1f]', p)
                    or p.endswith((" ", "."))):
                raise ValueError(f"the name {p!r} is not allowed on Windows; choose another name")
            if len(p) > 120:
                raise ValueError(f"the name {p[:40]!r}... is longer than 120 characters")
        return parts

    def _path(self, rel):
        parts = self._parts(rel)
        path = self.root.joinpath(*parts)
        base = self.root.resolve()
        resolved = path.resolve()
        if resolved != base and base not in resolved.parents:
            raise ValueError("the path cannot leave the board folder")
        return path, "/".join(parts)

    # ---------- reading ----------
    def list(self, folder=""):
        base, rel = self._path(folder)
        if not base.is_dir():
            raise ValueError(f"there is no folder {rel or '(board root)'!r}; call list_files with folder='' to see the top level")
        out = []
        for p in sorted(base.iterdir(), key=lambda q: (q.is_file(), q.name.lower())):
            if p.is_symlink():
                continue
            st = p.stat()
            entry = {"path": p.relative_to(self.root).as_posix(), "kind": "folder" if p.is_dir() else "file"}
            if p.is_file():
                entry["bytes"] = st.st_size
                entry["modified"] = datetime.fromtimestamp(st.st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            out.append(entry)
            if len(out) >= MAX_LIST:
                break
        return out

    def read(self, rel):
        path, rel = self._path(rel)
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"there is no file {rel!r}; use list_files to see what exists")
        if path.stat().st_size > MAX_FILE:
            raise ValueError("the file is larger than 1 MiB and is not read through this tool")
        try:
            return path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            raise ValueError("the file is not UTF-8 text") from None

    # ---------- writing ----------
    def check_writable(self, rel, *, owner=False):
        """Return (path, rel) if an agent (or the owner) may create this file, else raise."""
        path, rel = self._path(rel)
        if not rel:
            raise ValueError("give a file path, e.g. 'projects/solar/plan-v01.md'")
        name = rel.rsplit("/", 1)[-1]
        suffix = Path(name).suffix.lower()
        if suffix not in TEXT_SUFFIXES and name not in EXTRA_NAMES:
            raise ValueError(f"the file type {suffix or name!r} is not accepted; text and code files only, "
                             f"e.g. {', '.join(sorted(TEXT_SUFFIXES)[:12])} ...")
        folder = rel.rsplit("/", 1)[0] if "/" in rel else ""
        # Windows file names ignore case: 00-start/... is the same folder as 00-START/...
        if rel.split("/", 1)[0].casefold() == OWNER_FOLDER.casefold():
            exact = folder == OWNER_FOLDER or folder == STATE_FOLDER or folder.startswith(OWNER_FOLDER + "/")
            if not exact or (folder.casefold() == STATE_FOLDER.casefold() and folder != STATE_FOLDER):
                raise ValueError("write the owner folder exactly as 00-START/ and the state folder as "
                                 "00-START/state/ (same letters, same case)")
        if not owner and rel.startswith(OWNER_FOLDER + "/"):
            if folder != STATE_FOLDER:
                raise ValueError("00-START/ is written only by the owner; to propose a change, "
                                 "create a file in proposals/ and write an event that points to it")
            if not STATE_RE.match(name):
                raise ValueError("a state file must be named 00-START/state/CURRENT-STATE-YYYYMMDD-vNN.md")
        if path.exists() or path.is_symlink():
            raise ValueError(f"{rel!r} already exists and is never overwritten; "
                             "create a new version instead, e.g. with -v02 in the name")
        return path, rel

    def write(self, rel, content, *, owner=False, latest_event_id=None):
        path, rel = self.check_writable(rel, owner=owner)
        text = str(content or "")
        data = text.encode("utf-8")
        if len(data) > MAX_FILE:
            raise ValueError(f"the file is {len(data)} bytes; the limit is 1 MiB")
        if rel.rsplit("/", 1)[0] == STATE_FOLDER:
            if not STATE_RE.match(rel.rsplit("/", 1)[-1]):
                raise ValueError("a state file must be named 00-START/state/CURRENT-STATE-YYYYMMDD-vNN.md")
            self._check_state(rel, text, latest_event_id)
        with self.lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            try:
                fd = os.open(path, flags, 0o600)
            except FileExistsError:
                raise ValueError(f"{rel!r} already exists and is never overwritten") from None
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        return {"path": rel, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}

    # ---------- current state ----------
    def _check_state(self, rel, text, latest_event_id):
        newest = self.newest_state()
        name = rel.rsplit("/", 1)[-1]
        if newest and name <= newest.name:
            raise ValueError(f"a newer state already exists: {newest.name}; read it and create the next version")
        m = COVERS_RE.search(text)
        if not m:
            raise ValueError("a state file needs a line 'covers_through: <event number>' near the top")
        if latest_event_id is not None and int(m.group(1)) > latest_event_id:
            raise ValueError(f"covers_through {m.group(1)} is after the newest event ({latest_event_id})")
        if "## Unresolved" not in text:
            raise ValueError("a state file needs a section '## Unresolved' (write 'none' if nothing is open)")

    def newest_state(self):
        folder = self.root / STATE_FOLDER
        names = sorted(p.name for p in folder.iterdir() if p.is_file() and STATE_RE.match(p.name))
        return folder / names[-1] if names else None

    def state(self):
        """Return (name, text, covers_through) of the newest state, or (None, None, 0)."""
        path = self.newest_state()
        if not path:
            return None, None, 0
        text = path.read_text(encoding="utf-8")
        m = COVERS_RE.search(text)
        return path.name, text, int(m.group(1)) if m else 0
