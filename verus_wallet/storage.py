"""Password-encrypted wallet file (scrypt + AES-256-GCM) and app configuration."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

DATA_DIR = Path(os.environ.get("VERUS_WALLET_HOME", Path.home() / ".verus-electrum-wallet"))
CONFIG_PATH = DATA_DIR / "config.json"
DEFAULT_WALLET_PATH = DATA_DIR / "default_wallet.json"

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2 ** 15, 8, 1


class WrongPassword(Exception):
    pass


def _derive_key(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P,
                          maxmem=64 * 1024 * 1024, dklen=32)


def _atomic_write(path: Path, data: str, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o644)
    with os.fdopen(fd, "w") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def save_encrypted(path: Path, data: dict, password: str, compress: bool = False) -> None:
    salt, nonce = os.urandom(16), os.urandom(12)
    plaintext = json.dumps(data, separators=(",", ":") if compress else None).encode()
    if compress:
        plaintext = zlib.compress(plaintext, 6)
    ct = AESGCM(_derive_key(password, salt)).encrypt(nonce, plaintext, b"verus-wallet-v1")
    envelope = {
        "format": "verus-electrum-wallet",
        "version": 1,
        "compression": "zlib" if compress else "none",
        "kdf": {"name": "scrypt", "n": _SCRYPT_N, "r": _SCRYPT_R, "p": _SCRYPT_P,
                "salt": base64.b64encode(salt).decode()},
        "nonce": base64.b64encode(nonce).decode(),
        "ciphertext": base64.b64encode(ct).decode(),
    }
    _atomic_write(path, json.dumps(envelope, indent=None if compress else 2), private=True)


def load_encrypted(path: Path, password: str) -> dict:
    envelope = json.loads(path.read_text())
    if envelope.get("format") != "verus-electrum-wallet":
        raise ValueError("not a Verus Electrum wallet file")
    kdf = envelope["kdf"]
    key = hashlib.scrypt(password.encode(), salt=base64.b64decode(kdf["salt"]), n=kdf["n"],
                         r=kdf["r"], p=kdf["p"], maxmem=64 * 1024 * 1024, dklen=32)
    try:
        pt = AESGCM(key).decrypt(base64.b64decode(envelope["nonce"]),
                                 base64.b64decode(envelope["ciphertext"]), b"verus-wallet-v1")
    except InvalidTag:
        raise WrongPassword("incorrect password") from None
    if envelope.get("compression") == "zlib":
        pt = zlib.decompress(pt)
    return json.loads(pt)


# --------------------------------------------------------------------------- configuration

@dataclass
class ElectrumConfig:
    host: str = "umbrel.local"
    port: int = 50001
    use_ssl: bool = False
    verify_ssl: bool = False


@dataclass
class RPCConfig:
    enabled: bool = True
    mode: str = "direct"  # "direct" (verusd RPC port) or "mcp" (Umbrel MCP server's verus_rpc tool)
    host: str = "umbrel.local"
    port: int = 27486
    user: str = ""
    password: str = ""
    use_ssl: bool = False
    mcp_url: str = ""
    mcp_token: str = ""


@dataclass
class AppConfig:
    electrum: ElectrumConfig = field(default_factory=ElectrumConfig)
    rpc: RPCConfig = field(default_factory=RPCConfig)
    wallet_path: str = str(DEFAULT_WALLET_PATH)
    refresh_seconds: int = 30
    theme: str = "system"  # "system", "light" or "dark"

    @classmethod
    def load(cls) -> "AppConfig":
        if not CONFIG_PATH.exists():
            cfg = cls()
            cfg.save()
            return cfg
        raw = json.loads(CONFIG_PATH.read_text())
        return cls(
            electrum=ElectrumConfig(**raw.get("electrum", {})),
            rpc=RPCConfig(**raw.get("rpc", {})),
            wallet_path=raw.get("wallet_path", str(DEFAULT_WALLET_PATH)),
            refresh_seconds=int(raw.get("refresh_seconds", 30)),
            theme=raw.get("theme", "system"),
        )

    def save(self) -> None:
        # Contains the RPC password, so keep it private to the user.
        _atomic_write(CONFIG_PATH, json.dumps(asdict(self), indent=2), private=True)
