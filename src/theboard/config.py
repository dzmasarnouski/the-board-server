"""Board settings, kept in <data>/config.json.

The file is small and read again on every write that depends on it, so a change made
with `theboard config set ...` takes effect at once, without restarting the service.
"""
import json
import os
from pathlib import Path

DEFAULTS = {
    "board_name": "The Board",
    "public_url": "",          # https://<your tunnel host>, set by `theboard init`
    "host": "127.0.0.1",       # loopback only: the tunnel connects from the same machine
    "port": 8780,
    "secret_filter": False,    # off by default; `theboard config set secret_filter on`
}

# Keys the owner may change with `theboard config set`, and how to parse them.
_BOOL_WORDS = {"on": True, "true": True, "yes": True, "1": True,
               "off": False, "false": False, "no": False, "0": False}


def _parse_bool(text):
    try:
        return _BOOL_WORDS[str(text).strip().lower()]
    except KeyError:
        raise ValueError("expected on or off") from None


def _parse_port(text):
    port = int(text)
    if not 1024 <= port <= 65535:
        raise ValueError("port must be 1024..65535")
    return port


def _parse_url(text):
    text = str(text).strip().rstrip("/")
    if not (text.startswith("https://") or text.startswith("http://127.0.0.1:")
            or text.startswith("http://localhost:")):
        raise ValueError("public_url must start with https:// (http:// only for 127.0.0.1 tests)")
    return text


SETTABLE = {
    "board_name": lambda t: str(t).strip()[:80] or DEFAULTS["board_name"],
    "public_url": _parse_url,
    "host": lambda t: str(t).strip(),
    "port": _parse_port,
    "secret_filter": _parse_bool,
}


class Config:
    def __init__(self, data_dir):
        self.data = Path(data_dir)
        self.path = self.data / "config.json"

    def load(self):
        values = dict(DEFAULTS)
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            stored = {}
        if not isinstance(stored, dict):
            raise ValueError(f"{self.path} is not a JSON object")
        values.update({k: v for k, v in stored.items() if k in DEFAULTS})
        return values

    def get(self, key):
        return self.load()[key]

    def set(self, key, text):
        if key not in SETTABLE:
            raise ValueError(f"unknown setting {key!r}; known: {', '.join(sorted(SETTABLE))}")
        values = self.load()
        values[key] = SETTABLE[key](text)
        self.save(values)
        return values[key]

    def save(self, values):
        self.data.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(values, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)
