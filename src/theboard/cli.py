"""Owner command line: `theboard <command> --data <folder> ...`.

    init           create a new board (settings, first documents, first state)
    set-password   set or change the board password (asked twice, never shown)
    serve          run the server (the Windows service runs this)
    config         show settings, or `config set <key> <value>`
                   e.g. `config set secret_filter on` (takes effect at once)
    agents         list connected agents, or `agents revoke <name or client id>`
    event          write an event as the owner (author: owner)
    file           add a file as the owner, also into 00-START (`file add <path> <local file>`)
    backup         make a backup folder (`backup --to <folder> [--keep N]`)
    verify-backup  restore a backup into a temp folder and check it
    restore        restore a backup into a NEW data folder
    reindex        rebuild the search index from the journal
"""
import argparse
import getpass
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import __version__

DATA_ENV = "THEBOARD_DATA"
NAME_ENV = "THEBOARD_BOARD_NAME"


def _default_data():
    if os.environ.get(DATA_ENV):
        return os.environ[DATA_ENV]
    if os.name == "nt":
        return r"C:\TheBoard\data"
    return str(Path.home() / ".local" / "share" / "theboard")


def _print(obj):
    # Redirected output on Windows is not UTF-8: a Cyrillic board name would stop the command there.
    utf8 = (sys.stdout.encoding or "").lower().replace("-", "") == "utf8"
    print(json.dumps(obj, indent=2, ensure_ascii=not utf8))


def _board(args):
    from .board import Board
    return Board(args.data)


def _oauth(board):
    from .oauth import BoardOAuth
    return BoardOAuth(board.data / "oauth", board.config.get("public_url") or "https://unset.invalid")


def cmd_init(args):
    from .board import Board
    data = Path(args.data)
    board = Board(data)
    # install.ps1 passes the name of a NEW board in the environment: Windows PowerShell 5.1 breaks
    # quotes in command arguments. An existing board keeps its name.
    if args.board_name is None and not board.config.path.exists():
        args.board_name = os.environ.get(NAME_ENV) or None
    for key in ("public_url", "board_name", "port"):
        value = getattr(args, key)
        if value is not None:
            board.config.set(key, value)
    if not board.config.path.exists():
        board.config.save(board.config.load())
    written = board.seed()
    from .oauth import private
    for p in (data, data / "board", data / "oauth"):
        if p.exists():
            private(p)
    result = {"data": str(data), "settings": board.config.load(), "created": written}
    if not args.no_password_hint and not (data / "oauth" / "owner-password.json").exists():
        result["next"] = "theboard set-password --data " + str(data)
    _print(result)


def cmd_set_password(args):
    from .oauth import make_credential, private
    folder = Path(args.data) / "oauth"
    folder.mkdir(parents=True, exist_ok=True)
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
        again = password
    else:
        password = getpass.getpass("New board password: ")
        again = getpass.getpass("Repeat it: ")
    if password != again:
        raise SystemExit("The two passwords differ; nothing changed.")
    if len(password) < 12:
        raise SystemExit("Use at least 12 characters; nothing changed.")
    path = folder / "owner-password.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(make_credential(password)), encoding="utf-8")
    os.replace(tmp, path)
    private(path)
    print("Password set. Only a PBKDF2 hash is stored.")


def cmd_serve(args):
    from .app import serve
    serve(args.data, host=args.host, port=args.port, public_url=args.public_url)


def cmd_config(args):
    board = _board(args)
    if args.action == "set":
        if args.key is None or args.value is None:
            raise SystemExit("usage: theboard config set <key> <value>")
        value = board.config.set(args.key, args.value)
        _print({args.key: value})
        if args.key in ("host", "port", "public_url", "board_name"):
            print("Restart the service for this setting to take effect.")
        return
    _print(board.config.load())


def cmd_agents(args):
    board = _board(args)
    oauth = _oauth(board)
    if args.action == "revoke":
        if not args.name:
            raise SystemExit("usage: theboard agents revoke <agent name or client id>")
        n = oauth.revoke_agent(args.name)
        print(f"Revoked {n} connection(s)." if n else "No active connection with that name or id.")
        return

    def when(t):
        return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%MZ") if t else None
    _print([{**a, "created": when(a["created"]), "last_seen": when(a["last_seen"]),
             "revoked": when(a["revoked"])} for a in oauth.list_agents()])


def cmd_event(args):
    board = _board(args)
    content = args.content if args.content is not None else sys.stdin.read()
    event = board.journal.append(author="owner", provenance="owner-cli", content=content,
                                 type=args.type, project=args.project, source=args.source or "owner",
                                 evidence="VERIFIED", refs=args.refs, supersedes=args.supersedes)
    _print({k: event[k] for k in ("id", "uid", "created_at", "author", "type")})


def cmd_file(args):
    board = _board(args)
    text = Path(args.local).read_text(encoding="utf-8")
    _print(board.files.write(args.path, text, owner=True, latest_event_id=board.journal.last_id()))


def cmd_backup(args):
    from . import backup
    _print(backup.make(args.data, args.to, keep=args.keep))


def cmd_verify_backup(args):
    from . import backup
    _print(backup.verify(args.backup))


def cmd_restore(args):
    from . import backup
    print("Restored into", backup.restore(args.backup, args.data))


def cmd_reindex(args):
    print("Indexed", _board(args).journal.reindex(), "events.")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="theboard", description="The Board Server " + __version__)
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="command", required=True)

    def add(name, fn, help_):
        p = sub.add_parser(name, help=help_)
        p.add_argument("--data", default=_default_data(), help=f"data folder (or set {DATA_ENV})")
        p.set_defaults(fn=fn)
        return p

    p = add("init", cmd_init, "create a new board")
    p.add_argument("--public-url", dest="public_url")
    p.add_argument("--board-name", dest="board_name",
                   help=f"name of the board (default for a new board: {NAME_ENV}, else The Board)")
    p.add_argument("--port")
    p.add_argument("--no-password-hint", action="store_true",
                   help="do not suggest set-password (the Windows setup asks for the password itself)")
    p = add("set-password", cmd_set_password, "set or change the board password")
    p.add_argument("--password-stdin", action="store_true", help="read one line from stdin (for scripts)")
    p = add("serve", cmd_serve, "run the server")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.add_argument("--public-url", dest="public_url", help="override, for local tests only")
    p = add("config", cmd_config, "show or change settings")
    p.add_argument("action", nargs="?", choices=["show", "set"], default="show")
    p.add_argument("key", nargs="?")
    p.add_argument("value", nargs="?")
    p = add("agents", cmd_agents, "list or revoke connected agents")
    p.add_argument("action", nargs="?", choices=["list", "revoke"], default="list")
    p.add_argument("name", nargs="?")
    p = add("event", cmd_event, "write an event as the owner")
    p.add_argument("--type", default="owner_decision")
    p.add_argument("--project", default="global")
    p.add_argument("--source")
    p.add_argument("--refs", type=int, nargs="*")
    p.add_argument("--supersedes", type=int)
    p.add_argument("content", nargs="?", help="event text (default: read stdin)")
    p = add("file", cmd_file, "add a file as the owner")
    p.add_argument("action", choices=["add"])
    p.add_argument("path", help="path on the board, e.g. 00-START/AGENT-INSTRUCTIONS-v02.md")
    p.add_argument("local", help="local UTF-8 file to copy")
    p = add("backup", cmd_backup, "make a backup")
    p.add_argument("--to", required=True)
    p.add_argument("--keep", type=int)
    p = add("verify-backup", cmd_verify_backup, "check a backup by restoring it to a temp folder")
    p.add_argument("backup")
    p = add("restore", cmd_restore, "restore a backup into a new data folder")
    p.add_argument("backup")
    p = add("reindex", cmd_reindex, "rebuild the search index")

    args = ap.parse_args(argv)
    try:
        args.fn(args)
    except ValueError as e:
        raise SystemExit(f"error: {e}") from None


if __name__ == "__main__":
    main()
