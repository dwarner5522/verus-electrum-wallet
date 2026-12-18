"""verusd JSON-RPC client used for private (Sapling z-address) operations."""

from __future__ import annotations

import base64
import json
import threading
import time
import urllib.error
import urllib.request
from decimal import Decimal


class RPCError(Exception):
    pass


class RPCRefused(RPCError):
    """verusd turned this computer away (HTTP 403): its IP address is not in rpcallowip."""


class VerusRPC:
    def __init__(self, host: str, port: int, user: str, password: str,
                 use_ssl: bool = False, timeout: float = 60.0):
        scheme = "https" if use_ssl else "http"
        self.url = f"{scheme}://{host}:{port}/"
        self.timeout = timeout
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        self._auth = f"Basic {token}"
        self._id = 0

    def call(self, method: str, *params):
        self._id += 1
        body = json.dumps({"jsonrpc": "1.0", "id": self._id, "method": method,
                           "params": list(params)}, default=_json_default).encode()
        req = urllib.request.Request(self.url, data=body, headers={
            "Content-Type": "application/json", "Authorization": self._auth})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read(), parse_float=Decimal)
        except urllib.error.HTTPError as e:
            # verusd returns HTTP 500 with a JSON error body for RPC errors.
            try:
                payload = json.loads(e.read(), parse_float=Decimal)
            except Exception:
                if e.code == 401:
                    raise RPCError("RPC authentication failed (check rpcuser/rpcpassword)") from None
                if e.code == 403:
                    raise RPCRefused("verusd refused this computer's IP address. Add -rpcallowip=<its IP> to "
                                     "VERUSD_EXTRA_ARGS in the Verus app's docker-compose.yml and restart the "
                                     "app (Verus Node app updates replace that file, so re-add it after "
                                     "each update)") from None
                raise RPCError(f"HTTP {e.code}: {e.reason}") from None
        except urllib.error.URLError as e:
            raise RPCError(f"cannot reach verusd at {self.url}: {e.reason}") from None
        except TimeoutError:
            raise RPCError(f"verusd did not answer {method} within {self.timeout:.0f}s (it may be busy)") from None
        if payload.get("error"):
            err = payload["error"]
            raise RPCError(err.get("message", str(err)) if isinstance(err, dict) else str(err))
        return payload.get("result")

    # ------------------------------------------------------------------ private wallet helpers
    def info(self) -> dict:
        return self.call("getinfo")

    def list_z_addresses(self) -> list[str]:
        return [a for a in self.call("z_listaddresses") if a.startswith("zs")]

    def new_z_address(self) -> str:
        return self.call("z_getnewaddress", "sapling")

    def z_balance(self, address: str, minconf: int = 1) -> Decimal:
        return Decimal(str(self.call("z_getbalance", address, minconf)))

    def total_balance(self, minconf: int = 1) -> dict:
        return self.call("z_gettotalbalance", minconf)

    def z_received(self, address: str, minconf: int = 0) -> list[dict]:
        return self.call("z_listreceivedbyaddress", address, minconf)

    def new_transparent_address(self) -> str:
        return self.call("getnewaddress")

    def z_sendmany(self, from_address: str, recipients: list[dict],
                   minconf: int = 1, fee: Decimal = Decimal("0.0001")) -> str:
        """Returns an async operation id."""
        return self.call("z_sendmany", from_address, recipients, minconf, fee)

    def operation_status(self, opids: list[str] | None = None) -> list[dict]:
        return self.call("z_getoperationstatus", opids or [])

    def wait_operation(self, opid: str, timeout: float = 600.0, poll: float = 2.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            status = self.operation_status([opid])
            if status and status[0].get("status") in ("success", "failed", "cancelled"):
                self.call("z_getoperationresult", [opid])  # clear it from the node's queue
                return status[0]
            time.sleep(poll)
        raise RPCError("timed out waiting for the private transaction to be built")

    def export_viewing_key(self, address: str) -> str:
        return self.call("z_exportviewingkey", address)

    def export_spending_key(self, address: str) -> str:
        return self.call("z_exportkey", address)


class VerusMCP(VerusRPC):
    """Reach verusd through the Umbrel MCP server's `verus_rpc` tool.

    Useful when verusd's rpcallowip can't be changed: the MCP server runs on the Umbrel itself.
    It only forwards the methods it allows (key export, for example, is refused).
    """

    def __init__(self, url: str, token: str, timeout: float = 60.0):
        self.url = url
        self.timeout = timeout
        self._token = token if token.lower().startswith("bearer ") else f"Bearer {token}"
        self._session: str | None = None
        self._id = 0
        self._lock = threading.Lock()

    def _post(self, body: dict):
        headers = {"Authorization": self._token, "Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        if self._session:
            headers["Mcp-Session-Id"] = self._session
        req = urllib.request.Request(self.url, data=json.dumps(body, default=_json_default).encode(),
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                self._session = resp.headers.get("Mcp-Session-Id") or self._session
                text = resp.read().decode()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise RPCError("the Umbrel MCP server rejected the bearer token") from None
            raise RPCError(f"MCP server HTTP {e.code}: {e.reason}") from None
        except urllib.error.URLError as e:
            raise RPCError(f"cannot reach the MCP server at {self.url}: {e.reason}") from None
        if "data:" in text:  # streamable-HTTP responses may arrive as server-sent events
            text = "\n".join(line[5:] for line in text.splitlines() if line.startswith("data:"))
        return json.loads(text) if text.strip() else None

    def _initialize(self):
        self._session = None
        self._post({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
            "protocolVersion": "2025-03-26", "capabilities": {},
            "clientInfo": {"name": "verus-electrum-wallet", "version": "1"}}})
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call(self, method: str, *params):
        with self._lock:
            if self._session is None:
                self._initialize()
            self._id += 1
            body = {"jsonrpc": "2.0", "id": self._id, "method": "tools/call",
                    "params": {"name": "verus_rpc", "arguments": {"method": method, "params": list(params)}}}
            try:
                msg = self._post(body)
            except RPCError as e:
                if "HTTP 404" not in str(e) and "HTTP 400" not in str(e):
                    raise
                self._initialize()  # the server forgot our session (e.g. it restarted)
                msg = self._post(body)
        if msg.get("error"):
            raise RPCError(msg["error"].get("message", str(msg["error"])))
        result = msg["result"]
        text = "".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
        if result.get("isError"):
            raise RPCError(text.removeprefix("RPC error ").strip() or "MCP tool error")
        try:
            return json.loads(text, parse_float=Decimal)
        except json.JSONDecodeError:
            return text  # plain string results (addresses, txids, operation ids)


class FallbackRPC(VerusRPC):
    """Direct RPC that switches to the Umbrel MCP server while verusd refuses this computer.

    Updates of the Verus Node app replace its docker-compose.yml, which drops a manually added
    -rpcallowip, so direct RPC suddenly gets HTTP 403. Rather than losing private features until the
    setting is restored, calls go through the MCP server (which runs on the Umbrel itself), and
    direct RPC is retried every few minutes.
    """

    RETRY_DIRECT_SECONDS = 300

    def __init__(self, direct: VerusRPC, mcp: VerusMCP):
        self.direct = direct
        self.mcp = mcp
        self.url = direct.url
        self._refused_at: float | None = None
        self._lock = threading.Lock()

    @property
    def using_fallback(self) -> bool:
        return self._refused_at is not None

    def call(self, method: str, *params):
        with self._lock:
            retry_direct = (self._refused_at is None
                            or time.monotonic() - self._refused_at >= self.RETRY_DIRECT_SECONDS)
        if retry_direct:
            try:
                result = self.direct.call(method, *params)
            except RPCRefused:
                with self._lock:
                    self._refused_at = time.monotonic()
            else:
                with self._lock:
                    self._refused_at = None
                return result
        return self.mcp.call(method, *params)


def make_rpc(cfg) -> VerusRPC | None:
    """Build the RPC backend described by an RPCConfig, or None when private features are off."""
    if not cfg.enabled:
        return None
    mcp = VerusMCP(cfg.mcp_url, cfg.mcp_token) if cfg.mcp_url and cfg.mcp_token else None
    if cfg.mode == "mcp":
        return mcp
    if not cfg.user:
        return None
    direct = VerusRPC(cfg.host, cfg.port, cfg.user, cfg.password, cfg.use_ssl)
    return FallbackRPC(direct, mcp) if mcp else direct


def memo_to_hex(memo: str) -> str:
    data = memo.encode("utf-8")
    if len(data) > 512:
        raise ValueError("memo is longer than 512 bytes")
    return data.hex()


def memo_from_hex(memo_hex: str) -> str:
    try:
        data = bytes.fromhex(memo_hex)
    except ValueError:
        return ""
    data = data.rstrip(b"\x00")
    if not data or data[0] == 0xF6:  # 0xF6 = "no memo"
        return ""
    return data.decode("utf-8", errors="replace")


def _json_default(obj):
    if isinstance(obj, Decimal):
        return float(obj)
    raise TypeError(f"not JSON serializable: {type(obj)}")
