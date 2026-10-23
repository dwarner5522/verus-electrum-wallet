"""Minimal, thread-safe Electrum protocol (ElectrumX 1.4) client."""

from __future__ import annotations

import json
import socket
import ssl
import threading

from . import constants as C


class ElectrumError(Exception):
    pass


class ElectrumClient:
    def __init__(self, host: str, port: int, use_ssl: bool = False,
                 verify_ssl: bool = False, timeout: float = 120.0):
        self.host = host
        self.port = port
        self.use_ssl = use_ssl
        self.verify_ssl = verify_ssl
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._buf = b""
        self._id = 0
        self._lock = threading.RLock()
        self.server_version: str | None = None

    # ------------------------------------------------------------------ connection
    def connect(self) -> None:
        with self._lock:
            self.close()
            raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
            if self.use_ssl:
                ctx = ssl.create_default_context()
                if not self.verify_ssl:
                    # Umbrel's Electrum apps use self-signed certificates.
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                raw = ctx.wrap_socket(raw, server_hostname=self.host)
            raw.settimeout(self.timeout)
            self._sock = raw
            self._buf = b""
            result = self._call_locked("server.version", [C.CLIENT_NAME, C.ELECTRUM_PROTOCOL])
            self.server_version = result[0] if isinstance(result, list) else str(result)

    def close(self) -> None:
        with self._lock:
            if self._sock is not None:
                try:
                    self._sock.close()
                except OSError:
                    pass
            self._sock = None

    @property
    def connected(self) -> bool:
        return self._sock is not None

    # ------------------------------------------------------------------ low level
    def _send(self, payload) -> None:
        assert self._sock is not None
        self._sock.sendall(json.dumps(payload).encode() + b"\n")

    def _read_message(self):
        assert self._sock is not None
        while b"\n" not in self._buf:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise ConnectionError("server closed the connection")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        return json.loads(line)

    def _next_id(self) -> int:
        self._id += 1
        return self._id

    def _call_locked(self, method: str, params: list):
        req_id = self._next_id()
        self._send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        while True:
            msg = self._read_message()
            if isinstance(msg, dict) and msg.get("id") == req_id:
                if msg.get("error"):
                    raise ElectrumError(_error_text(msg["error"]))
                return msg.get("result")
            # Anything else is a subscription notification; ignore it.

    def _with_reconnect(self, fn):
        with self._lock:
            if self._sock is None:
                self.connect()
            try:
                return fn()
            except TimeoutError:
                # The server is overloaded. Re-sending the same request would only pile more work on
                # it (it keeps processing abandoned requests), so drop the connection and give up;
                # a late reply on this socket would be mismatched anyway.
                self.close()
                raise ConnectionError(f"server did not answer within {self.timeout:.0f}s (it may be busy)") from None
            except (OSError, ConnectionError, json.JSONDecodeError):
                # The connection dropped (e.g. the server restarted): reconnect and retry once.
                self.connect()
                return fn()

    # ------------------------------------------------------------------ public API
    def call(self, method: str, *params):
        return self._with_reconnect(lambda: self._call_locked(method, list(params)))

    def batch(self, calls: list[tuple[str, list]]) -> list:
        """Send several requests at once; returns results in order (exceptions in place of errors)."""
        if not calls:
            return []

        def run():
            ids = []
            payload = []
            for method, params in calls:
                rid = self._next_id()
                ids.append(rid)
                payload.append({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            self._send(payload)
            pending = set(ids)
            results: dict[int, object] = {}
            while pending:
                msg = self._read_message()
                for item in msg if isinstance(msg, list) else [msg]:
                    rid = item.get("id") if isinstance(item, dict) else None
                    if rid in pending:
                        pending.discard(rid)
                        results[rid] = (ElectrumError(_error_text(item["error"]))
                                        if item.get("error") else item.get("result"))
            return [results[i] for i in ids]

        return self._with_reconnect(run)

    # Convenience wrappers
    def tip(self) -> dict:
        return self.call("blockchain.headers.subscribe")

    def get_transaction(self, txid: str) -> str:
        return self.call("blockchain.transaction.get", txid)

    def broadcast(self, raw_hex: str) -> str:
        return self.call("blockchain.transaction.broadcast", raw_hex)

    def relay_fee(self) -> float:
        return self.call("blockchain.relayfee")


def _error_text(err) -> str:
    if isinstance(err, dict):
        return str(err.get("message", err))
    return str(err)
