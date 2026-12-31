"""Unit tests without a network: journal, files, state, secret filter, settings, backup.

    python -m unittest discover -s tests -v
Every test works in its own temporary folder.
"""
import contextlib
import io
import json
import os
import re
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from theboard import backup, cli, guard
from theboard.board import Board
from theboard.config import Config
from theboard.files import Files
from theboard.journal import Journal


class Temp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="theboard-test-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


class JournalTests(Temp):
    def setUp(self):
        super().setUp()
        self.j = Journal(self.tmp / "journal.sqlite3")

    def add(self, **kw):
        base = dict(author="claude", provenance="oauth", content="Solar inverter firmware checked")
        base.update(kw)
        return self.j.append(**base)

    def test_numbers_uid_time_author_set_by_server(self):
        a, b = self.add(), self.add(content="second")
        self.assertEqual((a["id"], b["id"]), (1, 2))
        self.assertRegex(a["uid"], r"^\d{4}-\d{2}-\d{2}T\d{4}Z-claude-[0-9a-f]{4}$")
        self.assertTrue(a["created_at"].endswith("Z"))
        self.assertEqual(a["author"], "claude")
        self.assertEqual(a["source"], "claude")  # empty source falls back to the author

    def test_append_only_enforced_by_sqlite(self):
        self.add()
        # closing(): `with connect()` alone does not close, and Windows cannot delete an open file
        with closing(sqlite3.connect(self.tmp / "journal.sqlite3")) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE events SET content='changed' WHERE id=1")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("DELETE FROM events WHERE id=1")
        self.assertEqual(self.j.get(1)["content"], "Solar inverter firmware checked")

    def test_validation_messages_name_the_field(self):
        cases = [
            (dict(content=""), "content"),
            (dict(content="x" * 12001), "12000"),
            (dict(type="gossip"), "type"),
            (dict(project="Bad Name"), "project"),
            (dict(evidence="maybe"), "evidence"),
            (dict(refs=["nonsense"]), "refs"),
            (dict(supersedes=99), "supersedes"),
            (dict(author="Owner Name"), "author"),
        ]
        for kw, word in cases:
            with self.subTest(kw=list(kw)):
                with self.assertRaises(ValueError) as ctx:
                    self.add(**kw)
                self.assertIn(word, str(ctx.exception))

    def test_correction_and_refs(self):
        self.add()
        c = self.add(type="correction", supersedes=1, refs=[1, "#1"], content="Correct firmware is 2.1")
        self.assertEqual(c["supersedes"], 1)
        self.assertEqual(c["refs"], [1, 1])

    def test_range_and_recent(self):
        for i in range(5):
            self.add(content=f"event {i}")
        r = self.j.range(after_id=1, through_id=4, limit=2)
        self.assertEqual([e["id"] for e in r["events"]], [2, 3])
        self.assertTrue(r["has_more"])
        r = self.j.range(after_id=r["next_after_id"], through_id=4)
        self.assertEqual([e["id"] for e in r["events"]], [4])
        self.assertFalse(r["has_more"])
        self.assertEqual([e["id"] for e in self.j.recent(2)], [4, 5])

    def test_search_any_language_and_filters(self):
        self.add(content="Пчёлы: итальянская семья потеряна", project="bees")
        self.add(content="Inverter restarted", project="solar", author="chatgpt")
        self.assertEqual(self.j.search("итальянск")[0]["project"], "bees")
        self.assertEqual(self.j.search("inverter", author="chatgpt")[0]["author"], "chatgpt")
        self.assertEqual(self.j.search("inverter", author="claude"), [])
        self.assertIn("preview", self.j.search("Пчёлы")[0])

    def test_lite_import_keeps_uid(self):
        e = self.add(provenance="lite-import", uid="2026-12-24T0435Z-chatgpt-19bd",
                     created_at="2026-12-24T04:35:12Z")
        self.assertEqual(e["uid"], "2026-12-24T0435Z-chatgpt-19bd")
        with self.assertRaises(sqlite3.IntegrityError):
            self.add(provenance="lite-import", uid="2026-12-24T0435Z-chatgpt-19bd")

    def test_reindex(self):
        self.add(content="unique-word-alpha")
        self.assertEqual(self.j.reindex(), 1)
        self.assertEqual(len(self.j.search("unique")), 1)


class FilesTests(Temp):
    def setUp(self):
        super().setUp()
        self.f = Files(self.tmp / "board")

    def test_create_only(self):
        self.f.write("projects/solar/plan-v1.md", "# Plan")
        with self.assertRaises(ValueError) as ctx:
            self.f.write("projects/solar/plan-v1.md", "other")
        self.assertIn("never overwritten", str(ctx.exception))
        self.assertEqual(self.f.read("projects/solar/plan-v1.md"), "# Plan")

    def test_code_files_accepted_with_clear_refusals(self):
        for name in ("tools/a.py", "tools/b.ps1", "tools/c.toml", "tools/.gitignore", "tools/x.json"):
            self.f.write(name, "x = 1\n")
        with self.assertRaises(ValueError) as ctx:
            self.f.write("tools/run.exe", "MZ")
        self.assertIn(".exe", str(ctx.exception))

    def test_paths_cannot_escape(self):
        for evil in ("../x.md", "..\\x.md", "/etc/passwd", "C:\\Windows\\win.ini", "a/../../x.md", "con.md"):
            with self.subTest(evil=evil):
                with self.assertRaises(ValueError):
                    self.f.write(evil, "x")
                with self.assertRaises(ValueError):
                    self.f.read(evil)

    def test_symlink_not_followed(self):
        outside = self.tmp / "outside.md"
        outside.write_text("secret")
        link = self.tmp / "board" / "projects"
        link.mkdir(parents=True)
        try:
            (link / "link.md").symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("no symlinks here")
        with self.assertRaises(ValueError):
            self.f.read("projects/link.md")
        self.assertNotIn("projects/link.md", [e["path"] for e in self.f.list("projects")])

    def test_owner_folder_protected_except_state(self):
        with self.assertRaises(ValueError) as ctx:
            self.f.write("00-START/AGENT-INSTRUCTIONS-v2.md", "new rules")
        self.assertIn("owner", str(ctx.exception))
        self.f.write("00-START/AGENT-INSTRUCTIONS-v2.md", "new rules", owner=True)
        with self.assertRaises(ValueError):
            self.f.write("00-START/state/notes.md", "x")

    def test_owner_folder_case_variants_refused(self):
        # On Windows these land in the real 00-START folder; they must not skip the checks.
        for evil in ("00-start/state/CURRENT-STATE-29991231-v99.md", "00-Start/AGENT-INSTRUCTIONS-v2.md",
                     "00-START/State/CURRENT-STATE-29991231-v99.md", "00-START/STATE/x.md"):
            with self.subTest(evil=evil):
                with self.assertRaises(ValueError):
                    self.f.write(evil, "covers_through: 0\n## Unresolved\nnone\n")
                with self.assertRaises(ValueError):
                    self.f.write(evil, "covers_through: 0\n## Unresolved\nnone\n", owner=True)
        self.assertIsNone(self.f.newest_state())

    def test_owner_state_also_checked(self):
        with self.assertRaises(ValueError):
            self.f.write("00-START/state/CURRENT-STATE-20261224-v01.md", "no header", owner=True)

    def test_state_rules(self):
        ok = "# State\ncovers_through: 3\n\n## Unresolved\nnone\n"
        with self.assertRaises(ValueError) as ctx:
            self.f.write("00-START/state/CURRENT-STATE-20261224-v01.md", "no header\n## Unresolved\n")
        self.assertIn("covers_through", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            self.f.write("00-START/state/CURRENT-STATE-20261224-v01.md", "covers_through: 1\n")
        self.assertIn("Unresolved", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            self.f.write("00-START/state/CURRENT-STATE-20261224-v01.md", ok, latest_event_id=2)
        self.assertIn("after the newest event", str(ctx.exception))
        self.f.write("00-START/state/CURRENT-STATE-20261224-v02.md", ok, latest_event_id=3)
        with self.assertRaises(ValueError) as ctx:
            self.f.write("00-START/state/CURRENT-STATE-20261224-v01.md", ok, latest_event_id=3)
        self.assertIn("newer state", str(ctx.exception))
        self.assertEqual(self.f.state()[0], "CURRENT-STATE-20261224-v02.md")
        self.assertEqual(self.f.state()[2], 3)


class GuardTests(unittest.TestCase):
    SECRETS = [
        "key sk-ant-api03-" + "a" * 40,
        "OPENAI sk-proj-" + "B" * 40,
        "ghp_" + "c" * 36,
        "AKIA" + "ABCDEFGHIJKLMNOP",
        "-----BEGIN OPENSSH PRIVATE KEY-----\nabc",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
        "password = hunter22secret",
        "api_key: 9f8e7d6c5b4a",
        "card 4111 1111 1111 1111",
        "4111-1111-1111-1111",
    ]
    FINE = [
        "Invoice 2026-12-12 for $12,345.67, phone 215-555-0123, order 4111 1111",
        "The password is in the password manager under 'Board'",
        "password: <REDACTED>",
        "SSN of the client is in the client folder",
        "token refresh works; tokens are stored as digests",
        "commit 46a0589f246fe713d801e3337dce9c725faf39c0",
        "123-45-6789",  # SSN/ITIN patterns are not part of the filter (owner decision, journal 2223)
    ]

    def test_off_by_default_lets_everything_through(self):
        for text in self.SECRETS:
            guard.check(False, text)

    def test_on_rejects_secrets(self):
        for text in self.SECRETS:
            with self.subTest(text=text[:20]):
                with self.assertRaises(guard.Rejected):
                    guard.check(True, text)

    def test_on_lets_ordinary_text_through(self):
        for text in self.FINE:
            with self.subTest(text=text[:20]):
                guard.check(True, text)


class ConfigTests(Temp):
    def test_defaults_and_set(self):
        c = Config(self.tmp)
        self.assertIs(c.get("secret_filter"), False)
        self.assertIs(c.set("secret_filter", "on"), True)
        self.assertIs(Config(self.tmp).get("secret_filter"), True)
        self.assertIs(c.set("secret_filter", "off"), False)
        with self.assertRaises(ValueError):
            c.set("secret_filter", "maybe")
        with self.assertRaises(ValueError):
            c.set("public_url", "http://example.com")
        with self.assertRaises(ValueError):
            c.set("nonsense", "1")


class InitTests(Temp):
    NAMES = ["Home Board", "Доска «Дом»", 'The "Solar" & Co\'s board', "back\\slash\\"]

    def init(self, data, *extra, encoding="utf-8", **env):
        raw = io.BytesIO()
        out = io.TextIOWrapper(raw, encoding=encoding)
        clean = {k: v for k, v in os.environ.items() if k != cli.NAME_ENV}
        with mock.patch.dict(os.environ, {**clean, **env}, clear=True), contextlib.redirect_stdout(out):
            cli.main(["init", "--data", str(data), "--public-url", "https://board.example.invalid", *extra])
        out.flush()
        return json.loads(raw.getvalue().decode(encoding))

    def test_new_board_takes_the_name_from_the_environment(self):
        for i, name in enumerate(self.NAMES):
            with self.subTest(name=name):
                data = self.tmp / f"d{i}"
                # cp1252: what redirected output uses on Windows; Cyrillic must not stop init
                shown = self.init(data, encoding="cp1252", THEBOARD_BOARD_NAME=name)
                self.assertEqual(shown["settings"]["board_name"], name)
                idx = Board(data).index()
                self.assertEqual(idx["board"], name)
                self.assertIn(name, idx["start_here"])

    def test_existing_board_keeps_its_name(self):
        first = self.init(self.tmp / "d", THEBOARD_BOARD_NAME="First")
        self.assertIn("set-password", first["next"])
        (self.tmp / "d" / "oauth").mkdir(exist_ok=True)
        (self.tmp / "d" / "oauth" / "owner-password.json").write_text("{}")
        second = self.init(self.tmp / "d", THEBOARD_BOARD_NAME="Second")
        self.assertNotIn("next", second)  # a password exists: no hint to set one
        self.assertEqual(Config(self.tmp / "d").get("board_name"), "First")

    def test_no_name_and_explicit_name(self):
        self.init(self.tmp / "a")
        self.assertEqual(Config(self.tmp / "a").get("board_name"), "The Board")
        self.init(self.tmp / "b", "--board-name", "Argument", THEBOARD_BOARD_NAME="Environment")
        self.assertEqual(Config(self.tmp / "b").get("board_name"), "Argument")


class InstallerInitTests(Temp):
    init = InitTests.init

    def test_installer_flag_hides_the_password_hint(self):
        shown = self.init(self.tmp / "d", "--no-password-hint")
        self.assertNotIn("next", shown)
        manual = self.init(self.tmp / "e")  # by hand: the hint stays
        self.assertIn("set-password", manual["next"])


class LastSeenTests(Temp):
    """theboard agents: last_seen moves on reads too, at most once per SEEN_EVERY (journal 2475)."""
    def setUp(self):
        super().setUp()
        from theboard import oauth
        self.oauth = oauth
        self.store = oauth.BoardOAuth(self.tmp / "oauth", "https://board.example.invalid")
        with self.store.db() as db:
            for cid, agent in (("c1", "reader"), ("c2", "gone")):
                db.execute("INSERT INTO agents (client_id, agent, created) VALUES (?,?,?)", (cid, agent, 1.0))
            db.execute("UPDATE agents SET revoked=2.0 WHERE client_id='c2'")

    def last(self, cid):
        return {a["client_id"]: a["last_seen"] for a in self.store.list_agents()}[cid]

    def test_read_updates_last_seen_once_per_interval(self):
        self.assertIsNone(self.last("c1"))
        self.assertTrue(self.store.seen("c1", now=1000.0))
        self.assertEqual(self.last("c1"), 1000.0)
        self.assertFalse(self.store.seen("c1", now=1000.0 + self.oauth.SEEN_EVERY - 1))
        self.assertEqual(self.last("c1"), 1000.0)  # no database write inside the interval
        self.assertTrue(self.store.seen("c1", now=1000.0 + self.oauth.SEEN_EVERY))
        self.assertEqual(self.last("c1"), 1000.0 + self.oauth.SEEN_EVERY)

    def test_revoked_client_is_not_touched(self):
        self.store.seen("c2", now=5000.0)
        self.assertIsNone(self.last("c2"))
        self.assertIsNone(self.store.agent_for("c2"))

    def test_write_path_still_sets_it(self):
        self.assertEqual(self.store.agent_for("c1"), "reader")
        self.assertIsNotNone(self.last("c1"))


class VersionFormTests(Temp):
    def test_shipped_texts_use_two_digit_versions(self):
        package = Path(cli.__file__).parent
        for path in sorted(package.glob("*.py")):
            with self.subTest(file=path.name):
                self.assertEqual(re.findall(r"-v\d(?!\d)", path.read_text(encoding="utf-8")), [])

    def test_older_file_names_stay_valid(self):
        f = Files(self.tmp / "board")
        for name in ("plan-v1.md", "plan-v2.md", "plan-v03.md"):
            f.write("projects/x/" + name, name)
            self.assertEqual(f.read("projects/x/" + name), name)


class BoardAndBackupTests(Temp):
    def make_board(self):
        board = Board(self.tmp / "data")
        board.config.set("public_url", "https://board.example.invalid")
        board.seed()
        return board

    def test_seed_and_index(self):
        board = self.make_board()
        self.assertEqual(board.seed(), [])  # second run writes nothing
        for i in range(3):
            board.journal.append(author="grok", provenance="oauth", content=f"event {i}")
        idx = board.index()
        self.assertIn("START HERE", idx["start_here"])
        self.assertIn("AGENT INSTRUCTIONS", idx["agent_instructions"])
        self.assertEqual(idx["covers_through"], 0)
        self.assertEqual([e["id"] for e in idx["events_after_state"]], [1, 2, 3])
        board.files.write("00-START/state/CURRENT-STATE-29991231-v01.md",
                          "covers_through: 2\n## Unresolved\nnone\n", latest_event_id=3)
        idx = board.index()
        self.assertEqual([e["id"] for e in idx["events_after_state"]], [3])

    def test_backup_verify_restore(self):
        board = self.make_board()
        board.journal.append(author="claude", provenance="oauth", content="backup marker zebra")
        board.files.write("projects/x/a.md", "hello")
        (board.data / "oauth").mkdir(exist_ok=True)
        (board.data / "oauth" / "owner-password.json").write_text("{}")
        result = backup.make(board.data, self.tmp / "backups")
        self.assertEqual(result["events"], 1)
        report = backup.verify(result["backup"])
        self.assertTrue(report["verified"])
        restored = self.tmp / "restored"
        backup.restore(result["backup"], restored)
        again = Board(restored)
        self.assertEqual(again.journal.get(1)["content"], "backup marker zebra")
        self.assertEqual(again.files.read("projects/x/a.md"), "hello")
        with self.assertRaises(ValueError):
            backup.restore(result["backup"], restored)  # never over an existing board
        # a damaged backup is caught
        target = Path(result["backup"]) / "board" / "projects" / "x" / "a.md"
        target.write_text("tampered")
        with self.assertRaises(ValueError) as ctx:
            backup.verify(result["backup"])
        self.assertIn("hash mismatch", str(ctx.exception))
        # a malformed journal is a ValueError with a clear message, not a raw sqlite3 traceback
        journal = Path(result["backup"]) / "journal.sqlite3"
        journal.write_bytes(b"SQLite format 3\x00" + b"\xff" * 4096)
        with self.assertRaises(ValueError) as ctx:
            backup.verify(result["backup"])
        self.assertIn("journal unreadable", str(ctx.exception))

    def test_backup_keep(self):
        board = self.make_board()
        import time
        names = []
        for _ in range(3):
            names.append(Path(backup.make(board.data, self.tmp / "b", keep=2)["backup"]).name)
            time.sleep(1.1)
        left = sorted(p.name for p in (self.tmp / "b").iterdir())
        self.assertEqual(left, names[1:])


if __name__ == "__main__":
    unittest.main()
