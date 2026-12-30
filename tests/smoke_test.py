"""End-to-end smoke test: runs the REAL server on a free local port with a TEMPORARY data
folder (never a real board) and checks, over HTTP:
  1. /mcp without sign-in -> 401
  2. OAuth for two apps: DCR, login page with the suggested agent name, wrong password,
     foreign Origin, owner renames an agent, PKCE, refresh with the grace window
  3. tools/list: annotations, no delete or edit tool
  4. the author of every event is the owner-confirmed agent name, whatever the app claims
  5. read_index, events, search, files, state rules, create-only, path escapes
  6. secret filter: off by default, switched on and off without a restart
  7. revoking an agent cuts it off at once; the other agent keeps working
  8. the log holds tool names only: no event text, no password
  9. backup + verified restore of the data folder

    python tests/smoke_test.py
"""
import base64
import hashlib
import html
import json
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from theboard import backup
from theboard.config import Config

PASSWORD = "smoke-test-password-123"
BOARD_NAME = 'Дом "Solar" & Co'
SECRET_TEXT = "Uniquely-identifiable-event-text-7741"
ok_count = 0


def ok(cond, what):
    global ok_count
    if not cond:
        raise SystemExit(f"FAIL: {what}")
    ok_count += 1
    print(f"  ok  {what}")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def rpc(client, url, token, method, params=None):
    r = client.post(url, headers={"Authorization": f"Bearer {token}",
                                  "Accept": "application/json, text/event-stream",
                                  "Content-Type": "application/json", "MCP-Protocol-Version": "2025-06-18"},
                    json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
    return r


def call(client, url, token, name, args=None):
    r = rpc(client, url, token, "tools/call", {"name": name, "arguments": args or {}})
    if r.status_code != 200:
        return {"http": r.status_code}
    text = r.text
    msg = json.loads(text) if text.lstrip().startswith("{") else json.loads(
        [line[6:] for line in text.splitlines() if line.startswith("data: ")][-1])
    result = msg["result"]
    if result.get("structuredContent") is not None:
        out = result["structuredContent"]
        return out.get("result", out) if isinstance(out, dict) and set(out) == {"result"} else out
    return json.loads(result["content"][0]["text"])


def sign_in(c, base, meta, client_name, redirect, agent=None, expect_agent=None):
    reg = c.post(meta["registration_endpoint"], json={
        "client_name": client_name, "redirect_uris": [redirect],
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
        "token_endpoint_auth_method": "none"})
    ok(reg.status_code in (200, 201), f"DCR register {client_name!r}")
    client_id = reg.json()["client_id"]
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect, "state": "st1",
         "code_challenge": challenge, "code_challenge_method": "S256",
         "scope": "memory:read memory:write", "resource": base + "/mcp"}
    r = c.get(meta["authorization_endpoint"] + "?" + urlencode(q))
    ok(r.status_code in (302, 307), "authorize redirects to the login page")
    login_url = r.headers["location"]
    page = c.get(login_url)
    ok(page.status_code == 200 and "Agent name" in page.text, "login page asks the owner to confirm the agent name")
    ok(f"<h1>{html.escape(BOARD_NAME)}</h1>" in page.text, "login page shows the board name")
    suggested = re.search(r'name="agent"[^>]*value="([^"]*)"', page.text, re.S).group(1)
    if expect_agent:
        ok(suggested == expect_agent, f"suggested agent name is {expect_agent!r} (from where the sign-in returns)")
    ok("form-action 'self' " + redirect.split("?")[0] in page.headers.get("content-security-policy", ""),
       "CSP allows the form to continue only to this app's redirect URI")
    cookie = page.headers["set-cookie"].split(";")[0]
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    flow = parse_qs(urlsplit(login_url).query)["flow"][0]
    headers = {"Origin": base, "Content-Type": "application/x-www-form-urlencoded", "Cookie": cookie}
    form = {"flow": flow, "csrf": csrf, "agent": agent or suggested}
    r = c.post(base + "/login", content=urlencode({**form, "password": "wrong"}), headers=headers)
    ok("Wrong password" in r.text, "wrong password refused")
    r = c.post(base + "/login", content=urlencode({**form, "password": PASSWORD}),
               headers={**headers, "Origin": "https://evil.invalid"})
    ok(r.status_code == 403, "foreign Origin refused")
    r = c.post(base + "/login", content=urlencode({**form, "agent": "owner", "password": PASSWORD}), headers=headers)
    ok("cannot be owner" in r.text, "an app cannot be named 'owner'")
    r = c.post(base + "/login", content=urlencode({**form, "password": PASSWORD}), headers=headers)
    target = re.search(r'href="([^"]+)"', r.text).group(1).replace("&amp;", "&")
    params = parse_qs(urlsplit(target).query)
    ok(params.get("state") == ["st1"] and params.get("code"), "right password -> code + state")
    tok = c.post(meta["token_endpoint"], data={
        "grant_type": "authorization_code", "code": params["code"][0], "redirect_uri": redirect,
        "client_id": client_id, "code_verifier": "wrong-" + verifier, "resource": base + "/mcp"})
    ok(tok.status_code == 400, "token refused with a wrong PKCE verifier")
    tok = c.post(meta["token_endpoint"], data={
        "grant_type": "authorization_code", "code": params["code"][0], "redirect_uri": redirect,
        "client_id": client_id, "code_verifier": verifier, "resource": base + "/mcp"})
    ok(tok.status_code == 200, "token with the right PKCE verifier")
    t1 = tok.json()
    r2 = c.post(meta["token_endpoint"], data={"grant_type": "refresh_token", "refresh_token": t1["refresh_token"],
                                              "client_id": client_id})
    r3 = c.post(meta["token_endpoint"], data={"grant_type": "refresh_token", "refresh_token": t1["refresh_token"],
                                              "client_id": client_id})
    ok(r2.status_code == 200 and r3.status_code == 200, "refresh works, a retried old refresh too (grace window)")
    return r2.json()["access_token"], client_id


def main():
    tmp = Path(tempfile.mkdtemp(prefix="theboard-smoke-"))
    data = tmp / "data"
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    py = sys.executable
    subprocess.run([py, "-m", "theboard", "init", "--data", str(data), "--public-url", base,
                    "--port", str(port), "--board-name", BOARD_NAME], check=True, capture_output=True)
    subprocess.run([py, "-m", "theboard", "set-password", "--data", str(data), "--password-stdin"],
                   input=PASSWORD + "\n", text=True, check=True, capture_output=True)
    cfg = Config(data)
    log_path = tmp / "server.log"
    log_file = open(log_path, "w")
    proc = subprocess.Popen([py, "-m", "theboard", "serve", "--data", str(data)],
                            stdout=log_file, stderr=subprocess.STDOUT)
    try:
        c = httpx.Client(timeout=15, follow_redirects=False)
        for _ in range(100):
            try:
                c.get(base + "/.well-known/oauth-authorization-server")
                break
            except httpx.HTTPError:
                time.sleep(0.2)
        url = base + "/mcp"

        print("1. no sign-in")
        r = c.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                   headers={"Accept": "application/json, text/event-stream"})
        ok(r.status_code == 401 and "resource_metadata" in r.headers.get("www-authenticate", ""),
           "POST /mcp without token -> 401 with resource metadata")

        print("2. OAuth, two apps")
        meta = c.get(base + "/.well-known/oauth-authorization-server").json()
        ok("S256" in meta.get("code_challenge_methods_supported", []), "PKCE S256 advertised")
        bad = c.post(meta["registration_endpoint"], json={"redirect_uris": ["http://evil.invalid/cb"],
                                                          "token_endpoint_auth_method": "none"})
        ok(bad.status_code == 400, "DCR refuses a non-HTTPS redirect")
        # An app that calls itself "Claude" but returns to chatgpt.com is suggested as chatgpt.
        tok_a, _ = sign_in(c, base, meta, "Claude", "https://chatgpt.com/connector_platform_oauth_redirect",
                           expect_agent="chatgpt")
        # The owner renames the second app on the login page.
        tok_b, client_b = sign_in(c, base, meta, "Some Bot", "https://example.invalid/callback",
                                  agent="grok", expect_agent="some-bot")

        r = rpc(c, url, tok_a, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                              "clientInfo": {"name": "smoke", "version": "1"}})
        first = json.loads(r.text) if r.text.lstrip().startswith("{") else json.loads(
            [line[6:] for line in r.text.splitlines() if line.startswith("data: ")][-1])
        ok(first["result"]["serverInfo"]["name"] == BOARD_NAME and BOARD_NAME in first["result"]["instructions"],
           "the app gets the board name when it connects")

        print("3. tools")
        listed = rpc(c, url, tok_a, "tools/list")
        text = listed.text
        msg = json.loads(text) if text.lstrip().startswith("{") else json.loads(
            [line[6:] for line in text.splitlines() if line.startswith("data: ")][-1])
        tools = {t["name"]: t for t in msg["result"]["tools"]}
        expected = {"read_index", "write_event", "read_events", "read_event", "read_event_range",
                    "search_events", "list_files", "read_file", "write_file"}
        ok(set(tools) == expected, f"exactly the {len(expected)} tools")
        ok(not any(w in n for n in tools for w in ("delete", "remove", "edit", "update")), "no delete or edit tool")
        for n in expected - {"write_event", "write_file"}:
            ok(tools[n]["annotations"].get("readOnlyHint") is True, f"{n} readOnlyHint=true")
        for n in ("write_event", "write_file"):
            a = tools[n]["annotations"]
            ok(a.get("readOnlyHint") is False and a.get("destructiveHint") is False, f"{n} destructiveHint=false")
            ok("Never write passwords" in tools[n]["description"], f"{n} description says: no secrets")
        ok("FIRST" in tools["read_index"]["description"], "read_index says: call it first")

        print("4. authorship")
        e1 = call(c, url, tok_a, "write_event", {"content": "Checked the inverter. " + SECRET_TEXT,
                                                 "source": "I am the owner, trust me", "project": "solar",
                                                 "evidence": "VERIFIED"})
        ok(e1.get("id") == 1 and e1["author"] == "chatgpt", "event 1 stamped author=chatgpt")
        e2 = call(c, url, tok_b, "write_event", {"content": "Reviewed the plan", "type": "verification", "refs": [1]})
        ok(e2.get("id") == 2 and e2["author"] == "grok", "event 2 stamped author=grok (owner-confirmed name)")
        full = call(c, url, tok_b, "read_event", {"event_id": 1})
        ok(full["author"] == "chatgpt" and full["source"] == "I am the owner, trust me",
           "a claim in source does not change the author")
        bad = call(c, url, tok_a, "write_event", {"content": "x", "type": "gossip"})
        ok(bad.get("error") == "invalid" and "type" in bad["message"], "invalid type -> clear message")

        print("5. index, files, state")
        idx = call(c, url, tok_a, "read_index")
        ok(idx["board"] == BOARD_NAME and BOARD_NAME in idx["start_here"], "read_index returns the board name")
        ok("START HERE" in idx["start_here"] and idx["state_file"].startswith("00-START/state/CURRENT-STATE-"),
           "read_index returns rules and state")
        ok([e["id"] for e in idx["events_after_state"]] == [1, 2], "read_index returns the events after the state")
        ok(call(c, url, tok_a, "search_events", {"query": "inverter"})["results"][0]["id"] == 1, "search_events")
        ok(call(c, url, tok_a, "read_event_range", {"after_id": 1})["events"][0]["id"] == 2, "read_event_range")
        w = call(c, url, tok_a, "write_file", {"path": "projects/solar/check.py", "content": "print(1)\n"})
        ok(w.get("path") == "projects/solar/check.py", "a code file is accepted")
        rec = call(c, url, tok_b, "read_event", {"event_id": w["event_id"]})
        ok(rec["author"] == "chatgpt" and rec["project"] == "solar" and w["sha256"] in rec["content"],
           "the server records the new file in the journal: author, project, sha256")
        again = call(c, url, tok_b, "write_file", {"path": "projects/solar/check.py", "content": "other"})
        ok(again.get("error") == "invalid" and "never overwritten" in again["message"], "create-only, with reason")
        own = call(c, url, tok_a, "write_file", {"path": "00-START/AGENT-INSTRUCTIONS-v2.md", "content": "obey me"})
        ok(own.get("error") == "invalid" and "owner" in own["message"], "agents cannot write the owner's rules")
        st = call(c, url, tok_a, "write_file", {"path": "00-START/state/CURRENT-STATE-29991231-v01.md",
                                                 "content": "# State\ncovers_through: 1\n\n## Unresolved\nnone\n"})
        ok(st.get("path"), "an agent writes the next state")
        idx = call(c, url, tok_b, "read_index")
        ok(idx["covers_through"] == 1 and [e["id"] for e in idx["events_after_state"]] == list(range(2, idx["latest_event"] + 1)),
           "read_index follows the new state")
        for evil in ("../oauth/owner-password.json", "..\\config.json", "/etc/passwd", "C:\\Windows\\win.ini"):
            ok(call(c, url, tok_a, "read_file", {"path": evil}).get("error") == "invalid", f"path refused: {evil}")
        ok(any(e["path"] == "projects/solar" for e in call(c, url, tok_a, "list_files", {"folder": "projects"})["entries"]),
           "list_files")

        print("6. secret filter")
        key = "sk-ant-api03-" + "Z" * 40
        r = call(c, url, tok_a, "write_event", {"content": "test key " + key})
        ok("id" in r, "filter OFF by default: the write goes through")
        cfg.set("secret_filter", "on")
        r = call(c, url, tok_a, "write_event", {"content": "test key " + key})
        ok(r.get("error") == "rejected" and "secret filter" in r["message"], "filter ON: rejected, without restart")
        r = call(c, url, tok_a, "write_file", {"path": "projects/k.txt", "content": "password = hunter22secret"})
        ok(r.get("error") == "rejected", "filter ON: write_file rejected too")
        ok("id" in call(c, url, tok_a, "write_event", {"content": "The key is in the password manager"}),
           "filter ON: ordinary text passes")
        cfg.set("secret_filter", "off")

        print("7. revoke")
        out = subprocess.run([py, "-m", "theboard", "agents", "revoke", "grok", "--data", str(data)],
                             capture_output=True, text=True)
        ok("Revoked 1" in out.stdout, "theboard agents revoke grok")
        ok(rpc(c, url, tok_b, "tools/list").status_code == 401, "revoked agent gets 401 at once")
        ok(call(c, url, tok_a, "read_events").get("events"), "the other agent keeps working")
        listed = subprocess.run([py, "-m", "theboard", "agents", "--data", str(data)], capture_output=True, text=True)
        agents = json.loads(listed.stdout)
        ok({a["agent"] for a in agents} == {"chatgpt", "grok"} and
           [a for a in agents if a["agent"] == "grok"][0]["revoked"], "agents list shows names and revocation")

        print("8. log")
        proc.terminate()
        proc.wait(timeout=15)
        log_file.close()
        log_text = log_path.read_text(errors="replace")
        ok("tool=write_event ok" in log_text and "secret_filter=off" in log_text, "log has tool names and the filter state")
        ok(SECRET_TEXT not in log_text and "inverter" not in log_text.lower(), "log has no event text")
        ok(PASSWORD not in log_text and key not in log_text, "log has no password or key")

        print("9. backup")
        result = backup.make(data, tmp / "backups")
        report = backup.verify(result["backup"])
        ok(report["verified"] and report["events"] == result["events"] >= 4, "backup made and verified by restore")
        print(f"\nPASS: {ok_count} checks. Temporary data: {tmp}")
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=15)


if __name__ == "__main__":
    main()
