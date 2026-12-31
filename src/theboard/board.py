"""One board: its data folder, journal, files, settings and sign-in state.

Data folder layout (back up this one folder and you have everything):
    config.json          settings (see config.py)
    journal.sqlite3      the journal (append-only)
    board/               files: 00-START, projects, handoff, proposals ...
    oauth/               password hash, clients, agents, token digests
"""
from datetime import datetime, timezone
from pathlib import Path

from . import texts
from .config import Config
from .files import Files
from .journal import Journal


class Board:
    def __init__(self, data_dir):
        self.data = Path(data_dir)
        self.config = Config(self.data)
        self.journal = Journal(self.data / "journal.sqlite3")
        self.files = Files(self.data / "board")
        self.oauth = None  # set by app.build()

    @property
    def name(self):
        return self.config.get("board_name")

    def agent_for(self, client_id):
        return self.oauth.agent_for(client_id) if self.oauth else None

    def seen(self, client_id):
        if self.oauth:
            self.oauth.seen(client_id)

    def seed(self):
        """Write the first owner documents and state if the board is new. Never overwrites."""
        board = self.name
        date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        seeds = {
            "00-START/START-HERE.md": texts.START_HERE.format(board=board),
            "00-START/AGENT-INSTRUCTIONS.md": texts.AGENT_INSTRUCTIONS.format(board=board),
            f"00-START/state/CURRENT-STATE-{date.replace('-', '')}-v01.md":
                texts.FIRST_STATE.format(board=board, date=date),
        }
        written = []
        for rel, text in seeds.items():
            if rel.startswith("00-START/state/") and self.files.newest_state():
                continue
            if not (self.files.root / rel).exists():
                self.files.write(rel, text, owner=True, latest_event_id=self.journal.last_id())
                written.append(rel)
        for folder in ("projects", "handoff", "proposals"):
            (self.files.root / folder).mkdir(exist_ok=True)
        return written

    def index(self, max_events=50):
        max_events = max(1, min(int(max_events or 50), 100))
        doc = {}
        for name in ("START-HERE.md", "AGENT-INSTRUCTIONS.md"):
            try:
                doc[name] = self.files.read("00-START/" + name)
            except ValueError:
                doc[name] = None
        state_name, state_text, covers = self.files.state()
        events = self.journal.range(after_id=covers, limit=max_events)
        return {
            "board": self.name,
            "start_here": doc["START-HERE.md"],
            "agent_instructions": doc["AGENT-INSTRUCTIONS.md"],
            "state_file": f"00-START/state/{state_name}" if state_name else None,
            "state": state_text,
            "covers_through": covers,
            "latest_event": self.journal.last_id(),
            "events_after_state": events["events"],
            "has_more": events["has_more"],
            "next_after_id": events["next_after_id"],
        }
