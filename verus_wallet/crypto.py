"""Hashing, Base58Check, keys and BIP32 derivation for Verus."""

from __future__ import annotations

import hashlib
import hmac
import struct

from coincurve import PrivateKey, PublicKey

from . import constants as C

SECP256K1_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
OP_DROP = 0x75
OP_CHECKCRYPTOCONDITION = 0xCC
EVAL_STAKEGUARD = 1


# --------------------------------------------------------------------------- hashes

def sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def sha256d(data: bytes) -> bytes:
    return sha256(sha256(data))


def _ripemd160_pure(msg: bytes) -> bytes:
    # Fallback for OpenSSL builds that dropped RIPEMD-160 from hashlib.
    def rol(x, n):
        return ((x << n) | (x >> (32 - n))) & 0xFFFFFFFF

    rl = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15,
          7, 4, 13, 1, 10, 6, 15, 3, 12, 0, 9, 5, 2, 14, 11, 8,
          3, 10, 14, 4, 9, 15, 8, 1, 2, 7, 0, 6, 13, 11, 5, 12,
          1, 9, 11, 10, 0, 8, 12, 4, 13, 3, 7, 15, 14, 5, 6, 2,
          4, 0, 5, 9, 7, 12, 2, 10, 14, 1, 3, 8, 11, 6, 15, 13]
    rr = [5, 14, 7, 0, 9, 2, 11, 4, 13, 6, 15, 8, 1, 10, 3, 12,
          6, 11, 3, 7, 0, 13, 5, 10, 14, 15, 8, 12, 4, 9, 1, 2,
          15, 5, 1, 3, 7, 14, 6, 9, 11, 8, 12, 2, 10, 0, 4, 13,
          8, 6, 4, 1, 3, 11, 15, 0, 5, 12, 2, 13, 9, 7, 10, 14,
          12, 15, 10, 4, 1, 5, 8, 7, 6, 2, 13, 14, 0, 3, 9, 11]
    sl = [11, 14, 15, 12, 5, 8, 7, 9, 11, 13, 14, 15, 6, 7, 9, 8,
          7, 6, 8, 13, 11, 9, 7, 15, 7, 12, 15, 9, 11, 7, 13, 12,
          11, 13, 6, 7, 14, 9, 13, 15, 14, 8, 13, 6, 5, 12, 7, 5,
          11, 12, 14, 15, 14, 15, 9, 8, 9, 14, 5, 6, 8, 6, 5, 12,
          9, 15, 5, 11, 6, 8, 13, 12, 5, 12, 13, 14, 11, 8, 5, 6]
    sr = [8, 9, 9, 11, 13, 15, 15, 5, 7, 7, 8, 11, 14, 14, 12, 6,
          9, 13, 15, 7, 12, 8, 9, 11, 7, 7, 12, 7, 6, 15, 13, 11,
          9, 7, 15, 11, 8, 6, 6, 14, 12, 13, 5, 14, 13, 13, 7, 5,
          15, 5, 8, 11, 14, 14, 6, 14, 6, 9, 12, 9, 12, 5, 15, 8,
          8, 5, 12, 9, 12, 5, 14, 6, 8, 13, 6, 5, 15, 13, 11, 11]
    kl = [0x00000000, 0x5A827999, 0x6ED9EBA1, 0x8F1BBCDC, 0xA953FD4E]
    kr = [0x50A28BE6, 0x5C4DD124, 0x6D703EF3, 0x7A6D76E9, 0x00000000]

    def f(j, x, y, z):
        if j < 16:
            return x ^ y ^ z
        if j < 32:
            return (x & y) | (~x & z)
        if j < 48:
            return (x | ~y) ^ z
        if j < 64:
            return (x & z) | (y & ~z)
        return x ^ (y | ~z)

    h = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0]
    ml = len(msg) * 8
    msg = msg + b"\x80" + b"\x00" * ((55 - len(msg)) % 64) + struct.pack("<Q", ml)
    for off in range(0, len(msg), 64):
        x = struct.unpack("<16I", msg[off:off + 64])
        al, bl, cl, dl, el = h
        ar, br, cr, dr, er = h
        for j in range(80):
            t = (rol((al + (f(j, bl, cl, dl) & 0xFFFFFFFF) + x[rl[j]] + kl[j // 16]) & 0xFFFFFFFF, sl[j]) + el) & 0xFFFFFFFF
            al, el, dl, cl, bl = el, dl, rol(cl, 10), bl, t
            t = (rol((ar + (f(79 - j, br, cr, dr) & 0xFFFFFFFF) + x[rr[j]] + kr[j // 16]) & 0xFFFFFFFF, sr[j]) + er) & 0xFFFFFFFF
            ar, er, dr, cr, br = er, dr, rol(cr, 10), br, t
        t = (h[1] + cl + dr) & 0xFFFFFFFF
        h[1] = (h[2] + dl + er) & 0xFFFFFFFF
        h[2] = (h[3] + el + ar) & 0xFFFFFFFF
        h[3] = (h[4] + al + br) & 0xFFFFFFFF
        h[4] = (h[0] + bl + cr) & 0xFFFFFFFF
        h[0] = t
    return struct.pack("<5I", *h)


def ripemd160(data: bytes) -> bytes:
    try:
        return hashlib.new("ripemd160", data).digest()
    except ValueError:
        return _ripemd160_pure(data)


def hash160(data: bytes) -> bytes:
    return ripemd160(sha256(data))


# --------------------------------------------------------------------------- base58

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58encode(data: bytes) -> str:
    n = int.from_bytes(data, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    pad = len(data) - len(data.lstrip(b"\x00"))
    return "1" * pad + out


def b58decode(s: str) -> bytes:
    n = 0
    for ch in s:
        idx = _B58.find(ch)
        if idx < 0:
            raise ValueError(f"invalid base58 character {ch!r}")
        n = n * 58 + idx
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(s) - len(s.lstrip("1"))
    return b"\x00" * pad + body


def b58check_encode(payload: bytes) -> str:
    return b58encode(payload + sha256d(payload)[:4])


def b58check_decode(s: str) -> bytes:
    raw = b58decode(s)
    if len(raw) < 5:
        raise ValueError("base58check string too short")
    payload, checksum = raw[:-4], raw[-4:]
    if sha256d(payload)[:4] != checksum:
        raise ValueError("bad base58 checksum")
    return payload


# --------------------------------------------------------------------------- addresses

def pubkey_to_address(pubkey: bytes) -> str:
    return b58check_encode(bytes([C.PUBKEY_ADDRESS]) + hash160(pubkey))


def decode_address(address: str) -> tuple[int, bytes]:
    """Return (version, hash160) for an R/b/i address."""
    payload = b58check_decode(address)
    if len(payload) != 21:
        raise ValueError("invalid address length")
    version = payload[0]
    if version not in (C.PUBKEY_ADDRESS, C.SCRIPT_ADDRESS, C.IDENTITY_ADDRESS):
        raise ValueError("not a Verus address")
    return version, payload[1:]


def is_transparent_address(address: str) -> bool:
    try:
        decode_address(address)
        return True
    except ValueError:
        return False


def is_sapling_address(address: str) -> bool:
    return address.startswith("zs1") and len(address) == 78


def address_to_script(address: str) -> bytes:
    version, h = decode_address(address)
    if version == C.PUBKEY_ADDRESS:
        return b"\x76\xa9\x14" + h + b"\x88\xac"  # P2PKH
    if version == C.SCRIPT_ADDRESS:
        return b"\xa9\x14" + h + b"\x87"  # P2SH
    raise ValueError("sending to VerusID i-addresses requires the full node; use the R-address of the identity")


def script_to_address(script: bytes) -> str | None:
    if len(script) == 25 and script[:3] == b"\x76\xa9\x14" and script[23:] == b"\x88\xac":
        return b58check_encode(bytes([C.PUBKEY_ADDRESS]) + script[3:23])
    if len(script) == 23 and script[:2] == b"\xa9\x14" and script[22:] == b"\x87":
        return b58check_encode(bytes([C.SCRIPT_ADDRESS]) + script[2:22])
    if len(script) == 35 and script[0] == 33 and script[34] == 0xAC:  # P2PK (compressed)
        return pubkey_to_address(script[1:34])
    if len(script) == 67 and script[0] == 65 and script[66] == 0xAC:  # P2PK (uncompressed)
        return pubkey_to_address(script[1:66])
    return None


def p2pkh_script(pubkey: bytes) -> bytes:
    return b"\x76\xa9\x14" + hash160(pubkey) + b"\x88\xac"


def p2pk_script(pubkey: bytes) -> bytes:
    return bytes([len(pubkey)]) + pubkey + b"\xac"


def script_hash(script: bytes) -> str:
    """Electrum protocol scripthash: reversed sha256 of the scriptPubKey, hex."""
    return sha256(script)[::-1].hex()


# --------------------------------------------------------------------------- Verus smart outputs

def _read_push(script: bytes, pos: int) -> tuple[bytes | None, int]:
    """The data pushed at script[pos] and the position after it; None if it is not a data push."""
    if pos >= len(script):
        return None, pos
    op = script[pos]
    if 0 < op < 0x4C:
        start, n = pos + 1, op
    elif op == 0x4C and pos + 1 < len(script):
        start, n = pos + 2, script[pos + 1]
    elif op == 0x4D and pos + 2 < len(script):
        start, n = pos + 3, struct.unpack_from("<H", script, pos + 1)[0]
    else:
        return None, pos
    if start + n > len(script):
        return None, pos
    return script[start:start + n], start + n


def _pushes(data: bytes) -> list[bytes] | None:
    out, pos = [], 0
    while pos < len(data):
        item, pos = _read_push(data, pos)
        if item is None:
            return None
        out.append(item)
    return out


def stakeguard_spenders(script: bytes) -> list[bytes]:
    """Who can spend a Verus StakeGuard output on their own: 20-byte key IDs or 33-byte public keys.

    Verus pays some staking rewards into a StakeGuard smart output instead of P2PKH:
        <master condition> OP_CHECKCRYPTOCONDITION <condition params> OP_DROP
    whose master condition is 1-of-n over the staker's key and the StakeGuard key (which can claim the
    reward only from a cheating staker). Returns [] for any other script.
    """
    if len(script) < 30 or script[-1] != OP_DROP:
        return []
    master, pos = _read_push(script, 0)
    if master is None or pos >= len(script) or script[pos] != OP_CHECKCRYPTOCONDITION:
        return []
    params, pos = _read_push(script, pos + 1)
    if params is None or pos != len(script) - 1:
        return []
    m_items, p_items = _pushes(master), _pushes(params)
    if not m_items or not p_items:
        return []
    # Each part starts with [version, eval code, m, n]; version 3 is the current format.
    m_hdr, p_hdr = m_items[0], p_items[0]
    if len(m_hdr) != 4 or len(p_hdr) != 4 or m_hdr[0] != 3 or p_hdr[0] != 3:
        return []
    if p_hdr[1] != EVAL_STAKEGUARD or m_hdr[2] != 1:
        return []
    dests = m_items[1:1 + m_hdr[3]]
    return [d for d in dests if len(d) in (20, 33)]


# --------------------------------------------------------------------------- WIF

def encode_wif(secret: bytes, compressed: bool = True) -> str:
    return b58check_encode(bytes([C.SECRET_KEY]) + secret + (b"\x01" if compressed else b""))


def decode_wif(wif: str) -> tuple[bytes, bool]:
    payload = b58check_decode(wif.strip())
    if payload[0] != C.SECRET_KEY:
        raise ValueError("not a Verus WIF private key")
    if len(payload) == 34 and payload[33] == 1:
        return payload[1:33], True
    if len(payload) == 33:
        return payload[1:33], False
    raise ValueError("invalid WIF length")


def pubkey_from_secret(secret: bytes, compressed: bool = True) -> bytes:
    return PrivateKey(secret).public_key.format(compressed=compressed)


def sign_digest(secret: bytes, digest: bytes) -> bytes:
    """DER-encoded, low-S ECDSA signature over a 32-byte digest."""
    return PrivateKey(secret).sign(digest, hasher=None)


def sign_digest_compact(secret: bytes, digest: bytes) -> bytes:
    """64-byte r||s low-S ECDSA signature, the form Verus smart transaction signatures use."""
    return PrivateKey(secret).sign_recoverable(digest, hasher=None)[:64]


def verify_digest(pubkey: bytes, signature_der: bytes, digest: bytes) -> bool:
    return PublicKey(pubkey).verify(signature_der, digest, hasher=None)


# --------------------------------------------------------------------------- BIP32

class BIP32Node:
    def __init__(self, secret: bytes | None, pubkey: bytes, chain_code: bytes):
        self.secret = secret
        self.pubkey = pubkey
        self.chain_code = chain_code

    @classmethod
    def from_seed(cls, seed: bytes) -> "BIP32Node":
        i = hmac.new(b"Bitcoin seed", seed, hashlib.sha512).digest()
        secret, chain = i[:32], i[32:]
        return cls(secret, pubkey_from_secret(secret), chain)

    def child(self, index: int) -> "BIP32Node":
        if index & C.BIP32_HARDENED:
            if self.secret is None:
                raise ValueError("cannot derive hardened child from public node")
            data = b"\x00" + self.secret + struct.pack(">I", index)
        else:
            data = self.pubkey + struct.pack(">I", index)
        i = hmac.new(self.chain_code, data, hashlib.sha512).digest()
        il, ir = int.from_bytes(i[:32], "big"), i[32:]
        if il >= SECP256K1_N:
            raise ValueError("invalid child, use next index")
        if self.secret is not None:
            k = (il + int.from_bytes(self.secret, "big")) % SECP256K1_N
            if k == 0:
                raise ValueError("invalid child, use next index")
            secret = k.to_bytes(32, "big")
            return BIP32Node(secret, pubkey_from_secret(secret), ir)
        pub = PublicKey(self.pubkey).add(i[:32]).format(compressed=True)
        return BIP32Node(None, pub, ir)

    def derive(self, path: str) -> "BIP32Node":
        node = self
        for part in path.split("/"):
            if part in ("m", ""):
                continue
            hardened = part.endswith("'") or part.endswith("h")
            idx = int(part.rstrip("'h"))
            node = node.child(idx | (C.BIP32_HARDENED if hardened else 0))
        return node

    def neutered(self) -> "BIP32Node":
        return BIP32Node(None, self.pubkey, self.chain_code)
