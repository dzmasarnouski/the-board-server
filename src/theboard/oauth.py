"""OAuth 2.1 for one owner and many agents (PKCE S256 + Dynamic Client Registration).

Each AI app that connects (ChatGPT, Claude, Grok ...) registers itself as a client.
On the sign-in page the owner types the board password and confirms the **agent name**
for that client (suggested from where the app will receive the sign-in). That name is
what the server writes as the author of every event the app creates. An app can call
itself anything when it registers; the owner-confirmed name is what counts.

Sign-in does not come back:
- access tokens last 1 hour and are refreshed silently;
- refresh tokens slide: each refresh issues a new one valid for a year;
- the previous refresh token stays valid for 120 s, so a retried refresh is not a logout;
- the client registration is extended on every token issue.

Only sha256 digests of tokens and codes are stored; the password is a PBKDF2 hash.
The MCP SDK does the protocol work: metadata, /register, /authorize, /token, PKCE checks.
"""
import asyncio
import hashlib
import hmac
import html
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from mcp.server.auth.provider import (
    AccessToken, AuthorizationCode, AuthorizationParams, OAuthAuthorizationServerProvider,
    RefreshToken, RegistrationError, TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.responses import HTMLResponse, PlainTextResponse

log = logging.getLogger("theboard")

SCOPES = ["memory:read", "memory:write"]
ACCESS_TTL = 3600
REFRESH_TTL = 365 * 86400
CLIENT_TTL = 400 * 86400
# `theboard agents` last_seen: updated on every tool call (reads too), at most once per this many
# seconds per app, so a busy reader does not write to the database on every call (journal 2475).
SEEN_EVERY = 300
REFRESH_GRACE = 120
FLOW_TTL = 600
MAX_CLIENTS = 100
LOGIN_PATH = "/login"
PBKDF2_ITERATIONS = 600_000
SUBJECT = "owner"
AGENT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
RESERVED_AGENTS = {"owner", "server", "system", "theboard", "lite-import"}

# Where an app receives the sign-in says more about it than the name it gives itself.
KNOWN_HOSTS = {
    "chatgpt.com": "chatgpt", "chat.openai.com": "chatgpt", "openai.com": "chatgpt",
    "claude.ai": "claude", "claude.com": "claude", "anthropic.com": "claude",
    "grok.com": "grok", "x.ai": "grok", "x.com": "grok",
    "gemini.google.com": "gemini",
}

_CSP_REDIRECT = re.compile(r"https://[a-z0-9.-]+(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~/-]*)?")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def make_credential(password, iterations=PBKDF2_ITERATIONS):
    salt = secrets.token_bytes(32)
    return {"salt": salt.hex(), "iterations": iterations,
            "hash": hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations).hex()}


def private(path):
    try:  # POSIX only; on Windows the folder ACL set by the installer protects the data
        path.chmod(0o600 if path.is_file() else 0o700)
    except OSError:
        pass


def suggest_agent(client_name, redirect_uri):
    host = (urlsplit(str(redirect_uri or "")).hostname or "").lower()
    for known, agent in KNOWN_HOSTS.items():
        if host == known or host.endswith("." + known):
            return agent
    slug = re.sub(r"[^a-z0-9]+", "-", (client_name or "").lower()).strip("-")[:32].strip("-")
    return slug if slug and slug not in RESERVED_AGENTS else "agent"


class BoardOAuth(OAuthAuthorizationServerProvider):
    def __init__(self, folder, public_url):
        self.public = public_url.rstrip("/")
        self.resource = self.public + "/mcp"
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        private(self.folder)
        self.dbpath = self.folder / "oauth.sqlite3"
        self.credential_path = self.folder / "owner-password.json"
        with self.db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS items (kind TEXT, key TEXT, body TEXT NOT NULL, "
                       "expires REAL NOT NULL, PRIMARY KEY(kind,key))")
            db.execute("CREATE TABLE IF NOT EXISTS attempts (at REAL NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS agents (client_id TEXT PRIMARY KEY, agent TEXT NOT NULL, "
                       "declared_name TEXT, redirect_host TEXT, created REAL NOT NULL, "
                       "last_seen REAL, revoked REAL)")
        private(self.dbpath)
        self._seen = {}  # client_id -> when last_seen was last written (this process only)
        self._seen_lock = threading.Lock()
        self.headers = {
            "Cache-Control": "no-store", "Pragma": "no-cache",
            "Referrer-Policy": "same-origin", "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
            "X-Content-Type-Options": "nosniff",
        }

    # ---------- storage ----------
    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.dbpath, timeout=10)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def put(self, db, kind, key, body, expires):
        db.execute("INSERT OR REPLACE INTO items VALUES (?,?,?,?)", (kind, key, json.dumps(body), expires))

    def get(self, db, kind, key):
        row = db.execute("SELECT body,expires FROM items WHERE kind=? AND key=?", (kind, key)).fetchone()
        if row is None or row[1] <= time.time():
            return None
        return json.loads(row[0])

    # ---------- agents ----------
    def agent_for(self, client_id):
        """The owner-confirmed agent name for a client, or None if unknown or revoked."""
        with self.db() as db:
            row = db.execute("SELECT agent, revoked FROM agents WHERE client_id=?", (client_id,)).fetchone()
            if not row or row[1]:
                return None
            now = time.time()
            db.execute("UPDATE agents SET last_seen=? WHERE client_id=?", (now, client_id))
        with self._seen_lock:
            self._seen[client_id] = now
        return row[0]

    def seen(self, client_id, now=None):
        """Note that this client used the board (any tool, reads too). Writes last_seen at most once
        per SEEN_EVERY seconds per client; revoked clients are not touched. True if it wrote."""
        now = time.time() if now is None else now
        with self._seen_lock:
            last = self._seen.get(client_id)
            if last is not None and now - last < SEEN_EVERY:
                return False
            self._seen[client_id] = now
        with self.db() as db:
            db.execute("UPDATE agents SET last_seen=? WHERE client_id=? AND revoked IS NULL", (now, client_id))
        return True

    def list_agents(self):
        with self.db() as db:
            rows = db.execute("SELECT client_id, agent, declared_name, redirect_host, created, last_seen, revoked "
                              "FROM agents ORDER BY created").fetchall()
        keys = ("client_id", "agent", "declared_name", "redirect_host", "created", "last_seen", "revoked")
        return [dict(zip(keys, r)) for r in rows]

    def revoke_agent(self, name_or_client_id):
        """Revoke every client with this agent name (or this one client id). Returns the count."""
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            ids = [r[0] for r in db.execute(
                "SELECT client_id FROM agents WHERE (agent=? OR client_id=?) AND revoked IS NULL",
                (name_or_client_id, name_or_client_id))]
            for client_id in ids:
                db.execute("UPDATE agents SET revoked=? WHERE client_id=?", (time.time(), client_id))
                for kind, key, body in db.execute(
                        "SELECT kind,key,body FROM items WHERE kind IN ('access','refresh','code')").fetchall():
                    if json.loads(body).get("client_id") == client_id:
                        db.execute("DELETE FROM items WHERE kind=? AND key=?", (kind, key))
                db.execute("DELETE FROM items WHERE kind='client' AND key=?", (client_id,))
        if ids:
            log.info("oauth: %d client(s) revoked", len(ids))
        return len(ids)

    def _revoked(self, db, client_id):
        row = db.execute("SELECT revoked FROM agents WHERE client_id=?", (client_id,)).fetchone()
        return bool(row and row[0])

    # ---------- clients (DCR) ----------
    async def get_client(self, client_id):
        with self.db() as db:
            if self._revoked(db, client_id):
                return None
            data = self.get(db, "client", client_id)
        return OAuthClientInformationFull.model_validate(data) if data else None

    async def register_client(self, client_info):
        for uri in client_info.redirect_uris or []:
            if urlsplit(str(uri)).scheme != "https":
                raise RegistrationError(error="invalid_redirect_uri", error_description="HTTPS redirect required")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM items WHERE expires<=?", (time.time(),))
            if db.execute("SELECT count(*) FROM items WHERE kind='client'").fetchone()[0] >= MAX_CLIENTS:
                raise RegistrationError(error="invalid_client_metadata", error_description="Registration limit reached")
            self.put(db, "client", client_info.client_id, client_info.model_dump(mode="json"), time.time() + CLIENT_TTL)
        log.info("oauth: client registered")

    # ---------- authorization ----------
    async def authorize(self, client, params):
        scopes = params.scopes or SCOPES
        if not set(scopes).issubset(SCOPES) or params.resource not in (None, self.resource):
            raise ValueError("Unsupported scopes or resource")
        flow = secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM items WHERE expires<=?", (time.time(),))
            if db.execute("SELECT count(*) FROM items WHERE kind='flow'").fetchone()[0] >= 100:
                raise ValueError("Too many pending sign-ins")
            known = db.execute("SELECT agent FROM agents WHERE client_id=?", (client.client_id,)).fetchone()
            self.put(db, "flow", digest(flow), {
                "client_id": client.client_id,
                "client_name": (client.client_name or "an app without a name")[:80],
                "agent": known[0] if known else suggest_agent(client.client_name, params.redirect_uri),
                "params": params.model_dump(mode="json"), "scopes": scopes,
            }, time.time() + FLOW_TTL)
        return self.public + LOGIN_PATH + "?" + urlencode({"flow": flow})

    async def load_authorization_code(self, client, authorization_code):
        with self.db() as db:
            data = self.get(db, "code", digest(authorization_code))
        if not data or data["client_id"] != client.client_id:
            return None
        return AuthorizationCode(code=authorization_code, **data)

    def issue(self, db, client_id, scopes, grant):
        now = int(time.time())
        access, refresh = secrets.token_urlsafe(40), secrets.token_urlsafe(48)
        common = {"client_id": client_id, "scopes": scopes, "resource": self.resource,
                  "subject": SUBJECT, "grant": grant}
        self.put(db, "access", digest(access), {**common, "expires_at": now + ACCESS_TTL}, now + ACCESS_TTL)
        self.put(db, "refresh", digest(refresh), {**common, "expires_at": now + REFRESH_TTL}, now + REFRESH_TTL)
        db.execute("UPDATE items SET expires=? WHERE kind='client' AND key=?", (now + CLIENT_TTL, client_id))
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_TTL,
                          refresh_token=refresh, scope=" ".join(scopes))

    async def exchange_authorization_code(self, client, authorization_code):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            key = digest(authorization_code.code)
            data = self.get(db, "code", key)
            if not data or data["client_id"] != client.client_id or self._revoked(db, client.client_id):
                raise TokenError(error="invalid_grant", error_description="Code expired or used")
            db.execute("DELETE FROM items WHERE kind='code' AND key=?", (key,))
            token = self.issue(db, client.client_id, data["scopes"], secrets.token_hex(16))
        log.info("oauth: signed in, tokens issued")
        return token

    async def load_access_token(self, token):
        with self.db() as db:
            data = self.get(db, "access", digest(token))
            if not data or self._revoked(db, data["client_id"]):
                return None
        data.pop("grant", None)
        return AccessToken(token=token, **data)

    async def load_refresh_token(self, client, refresh_token):
        with self.db() as db:
            data = self.get(db, "refresh", digest(refresh_token))
        if not data or data["client_id"] != client.client_id:
            return None
        data.pop("grant", None)
        data.pop("rotated", None)
        return RefreshToken(token=refresh_token, **data)

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            key = digest(refresh_token.token)
            data = self.get(db, "refresh", key)
            if (not data or data["client_id"] != client.client_id or self._revoked(db, client.client_id)
                    or not set(scopes).issubset(data["scopes"])):
                raise TokenError(error="invalid_grant", error_description="Refresh expired or used")
            if not data.get("rotated"):
                data["rotated"] = True
                self.put(db, "refresh", key, data, time.time() + REFRESH_GRACE)
            return self.issue(db, client.client_id, scopes or data["scopes"], data["grant"])

    async def revoke_token(self, token):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            data = self.get(db, "access", digest(token.token)) or self.get(db, "refresh", digest(token.token))
            if data:
                for kind, key, body in db.execute(
                        "SELECT kind,key,body FROM items WHERE kind IN ('access','refresh')").fetchall():
                    if json.loads(body).get("grant") == data["grant"]:
                        db.execute("DELETE FROM items WHERE kind=? AND key=?", (kind, key))
        log.info("oauth: token revoked")

    # ---------- sign-in page ----------
    def _login_headers(self, redirect_uri):
        parts = urlsplit(str(redirect_uri))
        source = f"{parts.scheme}://{parts.netloc}{parts.path}"
        if not _CSP_REDIRECT.fullmatch(source):
            return self.headers
        csp = self.headers["Content-Security-Policy"].replace("form-action 'self'", "form-action 'self' " + source, 1)
        return {**self.headers, "Content-Security-Policy": csp}

    def _cookie_name(self, flow):
        prefix = "__Host-tb-" if self.public.startswith("https://") else "tb-"
        return prefix + digest(flow)[:16]

    def page(self, flow, data, csrf, message="", board="The Board"):
        esc = html.escape
        note = f'<p class="err">{esc(message)}</p>' if message else ""
        host = urlsplit(str(data["params"]["redirect_uri"])).hostname or "?"
        body = f'''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(board)} — sign in</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:30rem;margin:3rem auto;padding:0 1rem;color:#222}}
h1{{font-size:1.4rem}}input{{font:inherit;width:100%;padding:.5rem;margin:.3rem 0 1rem;box-sizing:border-box}}
button{{font:inherit;padding:.6rem 1.2rem}}.muted{{color:#666;font-size:.9rem}}.err{{color:#b00020}}</style>
<h1>{esc(board)}</h1>
<p>The app <strong>{esc(data['client_name'])}</strong> (sign-in returns to <strong>{esc(host)}</strong>)
wants to read and add to this board.</p>
{note}
<form method="post" action="{LOGIN_PATH}">
<input type="hidden" name="flow" value="{esc(flow, quote=True)}">
<input type="hidden" name="csrf" value="{esc(csrf, quote=True)}">
<label>Agent name (written as the author of its events)<input name="agent" required maxlength="32"
 pattern="[a-z0-9][a-z0-9-]{{0,31}}" value="{esc(data['agent'], quote=True)}"></label>
<label>Board password<input type="password" name="password" required maxlength="256" autocomplete="current-password" autofocus></label>
<button type="submit">Sign in and allow</button></form>
<p class="muted">Lowercase letters, digits and dashes, e.g. chatgpt, claude, grok. You sign in once per app.
To refuse, close this page.</p></html>'''
        return HTMLResponse(body, headers=self._login_headers(data["params"]["redirect_uri"]))

    async def login(self, request):
        def fail(text, status=400):
            return PlainTextResponse(text, status_code=status, headers=self.headers)
        board = getattr(self, "board_name", "The Board")
        if request.method == "GET":
            flow = request.query_params.get("flow", "")
            if not 20 <= len(flow) <= 100:
                return fail("This sign-in has expired. Start connecting again from the app.")
            cookie, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            with self.db() as db:
                db.execute("BEGIN IMMEDIATE")
                data = self.get(db, "flow", digest(flow))
                if not data:
                    return fail("This sign-in has expired. Start connecting again from the app.")
                if data.get("done"):
                    return fail("This sign-in is already done. Start connecting again.", 403)
                data.update(cookie=digest(cookie), csrf=digest(csrf))
                db.execute("UPDATE items SET body=? WHERE kind='flow' AND key=?", (json.dumps(data), digest(flow)))
            response = self.page(flow, data, csrf, board=board)
            response.set_cookie(self._cookie_name(flow), cookie, max_age=FLOW_TTL,
                                secure=self.public.startswith("https://"), httponly=True, samesite="lax", path="/")
            return response
        if request.headers.get("origin") != self.public:
            log.warning("oauth: login form from a foreign origin rejected")
            return fail("Wrong form origin.", 403)
        if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
            return fail("Wrong form type.", 415)
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > 4096:
                return fail("Form too large.", 413)
        try:
            form = parse_qs(raw.decode("utf-8"), max_num_fields=6)
            flow, csrf, password = (form[name][0] for name in ("flow", "csrf", "password"))
            agent = form.get("agent", [""])[0].strip().lower()
        except (ValueError, KeyError, UnicodeError):
            return fail("Invalid form.")
        if not 20 <= len(flow) <= 100 or not 20 <= len(csrf) <= 100 or len(password) > 256:
            return fail("Invalid form.")
        cookie_name = self._cookie_name(flow)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            data = self.get(db, "flow", digest(flow))
            if not data or not hmac.compare_digest(data.get("csrf", ""), digest(csrf)) or not hmac.compare_digest(
                    data.get("cookie", ""), digest(request.cookies.get(cookie_name, ""))):
                return fail("This sign-in has expired or is invalid. Start connecting again.", 403)
            now = time.time()
            db.execute("DELETE FROM attempts WHERE at<?", (now - 900,))
            if db.execute("SELECT count(*) FROM attempts").fetchone()[0] >= 15:
                return fail("Too many attempts. Wait 15 minutes.", 429)
            db.execute("INSERT INTO attempts VALUES (?)", (now,))
        if not AGENT_RE.match(agent) or agent in RESERVED_AGENTS:
            return self.page(flow, data, csrf, "The agent name must be lowercase letters, digits and dashes, "
                             "and cannot be owner, server or system.", board=board)
        try:
            credential = json.loads(self.credential_path.read_text())
        except (OSError, ValueError):
            log.error("oauth: password is not set (run: theboard set-password)")
            return fail("The board password is not set on the server yet.", 503)
        calculated = await asyncio.to_thread(hashlib.pbkdf2_hmac, "sha256", password.encode(),
                                             bytes.fromhex(credential["salt"]), credential["iterations"])
        if not hmac.compare_digest(calculated.hex(), credential["hash"]):
            log.warning("oauth: wrong password")
            return self.page(flow, {**data, "agent": agent}, csrf, "Wrong password. Access not granted.", board=board)
        code = secrets.token_urlsafe(40)
        params = AuthorizationParams.model_validate(data["params"])
        record = AuthorizationCode(
            code=code, scopes=data["scopes"], expires_at=time.time() + 120,
            client_id=data["client_id"], code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=self.resource, subject=SUBJECT,
        )
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self.get(db, "flow", digest(flow))
            if not current or not hmac.compare_digest(current.get("csrf", ""), digest(csrf)):
                return fail("This sign-in is already done or has expired.", 403)
            done = current.get("done", 0)
            if done >= 4:
                return fail("This sign-in is already done. Start connecting again.", 403)
            if current.get("code"):
                db.execute("DELETE FROM items WHERE kind='code' AND key=?", (current["code"],))
            current.update(done=done + 1, code=digest(code))
            db.execute("UPDATE items SET body=? WHERE kind='flow' AND key=?", (json.dumps(current), digest(flow)))
            self.put(db, "code", digest(code), record.model_dump(mode="json", exclude={"code"}), record.expires_at)
            host = urlsplit(str(params.redirect_uri)).hostname or ""
            db.execute("INSERT INTO agents (client_id, agent, declared_name, redirect_host, created) "
                       "VALUES (?,?,?,?,?) ON CONFLICT(client_id) DO UPDATE SET agent=excluded.agent, "
                       "declared_name=excluded.declared_name, redirect_host=excluded.redirect_host, revoked=NULL",
                       (data["client_id"], agent, data["client_name"], host, time.time()))
        query = {"code": code}
        if params.state is not None:
            query["state"] = params.state
        uri = str(params.redirect_uri)
        target = uri + ("&" if "?" in uri else "?") + urlencode(query)
        log.info("oauth: password accepted, agent confirmed")
        # 200 + meta refresh, not 303: Chrome applies CSP form-action to every hop of a
        # redirect chain that starts with a form POST.
        return self.continue_page(target, board)

    def continue_page(self, target, board):
        esc = html.escape
        refresh_url = re.sub(r"['\";\s]", lambda m: "%{:02X}".format(ord(m.group(0))), target)
        body = f'''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="0;url='{esc(refresh_url, quote=True)}'">
<title>{esc(board)}</title><h1>{esc(board)}</h1>
<p>Access granted. Returning to the app…</p>
<p><a href="{esc(target, quote=True)}">Continue</a></p></html>'''
        return HTMLResponse(body, headers={**self.headers, "Referrer-Policy": "no-referrer"})


def install_login(mcp, provider):
    mcp.custom_route(LOGIN_PATH, methods=["GET", "POST"])(provider.login)
