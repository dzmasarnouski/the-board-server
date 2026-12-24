"""Build the ASGI app: MCP over streamable HTTP at /mcp, OAuth, sign-in page."""
import logging
import sys
from urllib.parse import urlsplit

from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from . import texts, tools
from .board import Board
from .oauth import SCOPES, BoardOAuth, install_login

MAX_BODY = 2 * 1024 * 1024


def build(data_dir, public_url=None, port=None):
    board = Board(data_dir)
    cfg = board.config.load()
    public_url = (public_url or cfg["public_url"]).rstrip("/")
    if not public_url:
        raise SystemExit("public_url is not set: run `theboard init --public-url https://<your host>` first")
    port = port or cfg["port"]
    provider = BoardOAuth(board.data / "oauth", public_url)
    provider.board_name = cfg["board_name"]
    board.oauth = provider
    mcp = MCPServer(
        cfg["board_name"],
        instructions=texts.INSTRUCTIONS.format(board=cfg["board_name"]),
        auth_server_provider=provider,
        auth=AuthSettings(
            issuer_url=public_url,
            resource_server_url=public_url + "/mcp",
            validate_token_resource=True,
            required_scopes=SCOPES,
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=SCOPES, default_scopes=SCOPES),
            revocation_options=RevocationOptions(enabled=True),
        ),
        log_level="WARNING",
    )
    tools.register(mcp, board)
    install_login(mcp, provider)
    public_host = urlsplit(public_url).netloc
    app = mcp.streamable_http_app(
        stateless_http=True,  # a restart of the service never breaks an app's session
        max_request_body_size=MAX_BODY,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=sorted({public_host, f"127.0.0.1:{port}", f"localhost:{port}"}),
            allowed_origins=[public_url],
        ),
    )
    return app, board


def serve(data_dir, host=None, port=None, public_url=None):
    import uvicorn

    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(message)s")
    # Only our own short lines: no access log (URLs carry sign-in ids), no content anywhere.
    for noisy in ("mcp", "httpx", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    app, board = build(data_dir, public_url, port)
    cfg = board.config.load()
    host = host or cfg["host"]
    port = port or cfg["port"]
    logging.getLogger("theboard").info("start: listening on %s:%s, secret_filter=%s",
                                       host, port, "on" if cfg["secret_filter"] else "off")
    uvicorn.run(app, host=host, port=port, access_log=False, log_level="warning",
                proxy_headers=False, server_header=False)
