"""Minimal MCP (streamable HTTP) client for the Safe Cell MDP station.

Stdlib only. The bearer token is read from a file (default
software/secrets/mdp_token) or the MDP_TOKEN env var; it is never logged.
"""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_URL = "https://mdp-station-1.tail1f333f.ts.net:8443/mcp"
DEFAULT_TOKEN_FILE = Path(__file__).resolve().parents[1] / "secrets" / "mdp_token"
PROTOCOL_VERSION = "2025-03-26"


class MDPError(RuntimeError):
    """Raised for transport, auth or tool errors."""


def _load_token(token_file: Path | None) -> str:
    env = os.environ.get("MDP_TOKEN")
    if env:
        return env.strip()
    path = Path(os.environ.get("MDP_TOKEN_FILE", token_file or DEFAULT_TOKEN_FILE))
    try:
        return path.read_text().strip()
    except OSError as exc:
        raise MDPError(f"cannot read token file {path}: {exc.strerror}") from None


def token_claims(token: str) -> dict:
    """Decode (not verify) the JWT payload so we can show scopes/expiry."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload))
    except Exception:
        return {}


class MDPClient:
    def __init__(self, url: str | None = None, token_file: Path | None = None, timeout: float = 20.0):
        self.url = url or os.environ.get("MDP_URL", DEFAULT_URL)
        self.timeout = timeout
        self._token = _load_token(token_file)
        self._session: str | None = None
        self._connected = False
        self._ids = 0

    # -- token ---------------------------------------------------------
    @property
    def claims(self) -> dict:
        return token_claims(self._token)

    def seconds_until_expiry(self) -> float | None:
        exp = self.claims.get("exp")
        return None if exp is None else exp - time.time()

    # -- transport -----------------------------------------------------
    def _post(self, body: dict, with_session: bool = True) -> tuple[dict, dict]:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if with_session and self._session:
            headers["mcp-session-id"] = self._session
        req = urllib.request.Request(self.url, json.dumps(body).encode(), headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode()
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise MDPError("401 unauthorized: token missing, invalid or expired") from None
            raise MDPError(f"HTTP {exc.code} from MDP") from None
        except (urllib.error.URLError, TimeoutError) as exc:
            raise MDPError(f"cannot reach MDP at {self.url}: {getattr(exc, 'reason', exc)}") from None
        return self._parse(raw), hdrs

    @staticmethod
    def _parse(raw: str) -> dict:
        if not raw.strip():
            return {}
        data = [ln[5:].strip() for ln in raw.splitlines() if ln.startswith("data:")]
        text = data[-1] if data else raw
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            raise MDPError("unparseable response from MDP") from None

    def _rpc(self, method: str, params: dict | None = None) -> dict:
        self._ids += 1
        body = {"jsonrpc": "2.0", "id": self._ids, "method": method}
        if params is not None:
            body["params"] = params
        reply, _ = self._post(body)
        if "error" in reply:
            raise MDPError(f"{method}: {reply['error'].get('message', reply['error'])}")
        return reply.get("result", {})

    # -- session -------------------------------------------------------
    def connect(self) -> dict:
        self._session = None
        self._connected = False
        body = {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "safe-cell", "version": "0.1"},
            },
        }
        reply, hdrs = self._post(body, with_session=False)
        # Stateful servers (the station) return a session id; stateless ones (the guard) do not.
        self._session = hdrs.get("mcp-session-id")
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._connected = True
        return reply.get("result", {})

    # -- public API ----------------------------------------------------
    def list_tools(self) -> list[dict]:
        if not self._connected:
            self.connect()
        return self._rpc("tools/list").get("tools", [])

    def call(self, tool: str, arguments: dict | None = None):
        """Call an MDP tool; returns parsed JSON when possible, else text."""
        if not self._connected:
            self.connect()
        try:
            result = self._rpc("tools/call", {"name": tool, "arguments": arguments or {}})
        except MDPError as exc:
            if "HTTP 4" in str(exc) and "401" not in str(exc):  # stale session: reconnect once
                self.connect()
                result = self._rpc("tools/call", {"name": tool, "arguments": arguments or {}})
            else:
                raise
        text = "".join(c.get("text", "") for c in result.get("content", []))
        if result.get("isError"):
            raise MDPError(f"{tool} failed: {text}")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text
