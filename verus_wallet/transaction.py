"""Verus transaction parsing, Sapling (v4) serialization and ZIP-243 signing."""

from __future__ import annotations

import hashlib
import io
import struct
from dataclasses import dataclass, field

from . import constants as C
from .crypto import sha256d, sign_digest, sign_digest_compact


# --------------------------------------------------------------------------- varint helpers

def write_varint(n: int) -> bytes:
    if n < 0xFD:
        return bytes([n])
    if n <= 0xFFFF:
        return b"\xfd" + struct.pack("<H", n)
    if n <= 0xFFFFFFFF:
        return b"\xfe" + struct.pack("<I", n)
    return b"\xff" + struct.pack("<Q", n)


def read_varint(f: io.BytesIO) -> int:
    b = f.read(1)[0]
    if b < 0xFD:
        return b
    if b == 0xFD:
        return struct.unpack("<H", f.read(2))[0]
    if b == 0xFE:
        return struct.unpack("<I", f.read(4))[0]
    return struct.unpack("<Q", f.read(8))[0]


def _read_exact(f: io.BytesIO, n: int) -> bytes:
    data = f.read(n)
    if len(data) != n:
        raise ValueError("truncated transaction")
    return data


def push_data(data: bytes) -> bytes:
    n = len(data)
    if n < 0x4C:
        return bytes([n]) + data
    if n <= 0xFF:
        return b"\x4c" + bytes([n]) + data
    return b"\x4d" + struct.pack("<H", n) + data


def smart_signature(pubkey: bytes, compact_sig: bytes) -> bytes:
    """Verus smart transaction signature (CSmartTransactionSignatures) for one secp256k1 key:
    version 1, SIGHASH_ALL, one signature of type secp256k1, then the public key and r||s."""
    return (bytes([1, C.SIGHASH_ALL, 1, 1, len(pubkey)]) + pubkey
            + bytes([len(compact_sig)]) + compact_sig)


# --------------------------------------------------------------------------- data classes

@dataclass
class TxIn:
    prev_txid: str                 # big-endian hex, as displayed
    prev_index: int
    script_sig: bytes = b""
    sequence: int = 0xFFFFFFFF
    # Signing metadata (not serialized)
    value: int = 0
    script_code: bytes = b""
    secret: bytes | None = None
    pubkey: bytes | None = None
    is_p2pk: bool = False
    is_stakeguard: bool = False   # Verus StakeGuard smart output (see crypto.stakeguard_spenders)

    @property
    def is_coinbase(self) -> bool:
        return self.prev_txid == "00" * 32 and self.prev_index == 0xFFFFFFFF

    def serialize_outpoint(self) -> bytes:
        return bytes.fromhex(self.prev_txid)[::-1] + struct.pack("<I", self.prev_index)


@dataclass
class TxOut:
    value: int
    script: bytes

    def serialize(self) -> bytes:
        return struct.pack("<q", self.value) + write_varint(len(self.script)) + self.script


@dataclass
class Transaction:
    version: int = C.SAPLING_TX_VERSION
    overwintered: bool = True
    version_group_id: int = C.SAPLING_VERSION_GROUP_ID
    inputs: list[TxIn] = field(default_factory=list)
    outputs: list[TxOut] = field(default_factory=list)
    lock_time: int = 0
    expiry_height: int = 0
    value_balance: int = 0          # Sapling net value (positive = leaves shielded pool)
    n_shielded_spends: int = 0
    n_shielded_outputs: int = 0
    n_joinsplits: int = 0
    vpub_new_total: int = 0          # Sprout value leaving the shielded pool
    vpub_old_total: int = 0          # Sprout value entering the shielded pool
    raw_tail: bytes = b""            # shielded data we keep verbatim when re-serializing

    # ------------------------------------------------------------------ parsing
    @classmethod
    def from_hex(cls, hexstr: str) -> "Transaction":
        return cls.parse(bytes.fromhex(hexstr))

    @classmethod
    def parse(cls, raw: bytes) -> "Transaction":
        f = io.BytesIO(raw)
        header = struct.unpack("<I", _read_exact(f, 4))[0]
        overwintered = bool(header >> 31)
        version = header & 0x7FFFFFFF
        tx = cls(version=version, overwintered=overwintered, version_group_id=0)
        if overwintered:
            tx.version_group_id = struct.unpack("<I", _read_exact(f, 4))[0]
        is_sapling = overwintered and tx.version_group_id == C.SAPLING_VERSION_GROUP_ID and version == 4

        for _ in range(read_varint(f)):
            prev = _read_exact(f, 32)[::-1].hex()
            idx = struct.unpack("<I", _read_exact(f, 4))[0]
            script = _read_exact(f, read_varint(f))
            seq = struct.unpack("<I", _read_exact(f, 4))[0]
            tx.inputs.append(TxIn(prev, idx, script, seq))
        for _ in range(read_varint(f)):
            value = struct.unpack("<q", _read_exact(f, 8))[0]
            tx.outputs.append(TxOut(value, _read_exact(f, read_varint(f))))
        tx.lock_time = struct.unpack("<I", _read_exact(f, 4))[0]
        if overwintered:
            tx.expiry_height = struct.unpack("<I", _read_exact(f, 4))[0]

        tail_start = f.tell()
        if is_sapling:
            tx.value_balance = struct.unpack("<q", _read_exact(f, 8))[0]
            tx.n_shielded_spends = read_varint(f)
            _read_exact(f, 384 * tx.n_shielded_spends)
            tx.n_shielded_outputs = read_varint(f)
            _read_exact(f, 948 * tx.n_shielded_outputs)
        if version >= 2:
            tx.n_joinsplits = read_varint(f)
            js_size = 1698 if is_sapling else 1802  # Groth16 vs PHGR13 proofs
            for _ in range(tx.n_joinsplits):
                js = _read_exact(f, js_size)
                vpub_old, vpub_new = struct.unpack("<qq", js[:16])
                tx.vpub_old_total += vpub_old
                tx.vpub_new_total += vpub_new
            if tx.n_joinsplits:
                _read_exact(f, 32 + 64)  # joinSplitPubKey + joinSplitSig
        if is_sapling and (tx.n_shielded_spends or tx.n_shielded_outputs):
            _read_exact(f, 64)  # bindingSig
        tx.raw_tail = raw[tail_start:f.tell()]
        if f.read(1):
            raise ValueError("trailing data after transaction")
        return tx

    # ------------------------------------------------------------------ serialization
    def header(self) -> int:
        return self.version | (0x80000000 if self.overwintered else 0)

    def serialize(self) -> bytes:
        out = struct.pack("<I", self.header())
        if self.overwintered:
            out += struct.pack("<I", self.version_group_id)
        out += write_varint(len(self.inputs))
        for txin in self.inputs:
            out += txin.serialize_outpoint() + write_varint(len(txin.script_sig)) + txin.script_sig
            out += struct.pack("<I", txin.sequence)
        out += write_varint(len(self.outputs))
        for txout in self.outputs:
            out += txout.serialize()
        out += struct.pack("<I", self.lock_time)
        if self.overwintered:
            out += struct.pack("<I", self.expiry_height)
        if self.raw_tail:
            out += self.raw_tail
        elif self.overwintered and self.version == 4:
            # valueBalance, no spends, no outputs, no joinsplits (and therefore no bindingSig)
            out += struct.pack("<q", 0) + b"\x00\x00\x00"
        return out

    def to_hex(self) -> str:
        return self.serialize().hex()

    def txid(self) -> str:
        return sha256d(self.serialize())[::-1].hex()

    # ------------------------------------------------------------------ ZIP-243 signature hash
    def sighash(self, input_index: int, hash_type: int = C.SIGHASH_ALL,
                branch_id: int = C.SAPLING_BRANCH_ID) -> bytes:
        if not (self.overwintered and self.version == 4 and self.version_group_id == C.SAPLING_VERSION_GROUP_ID):
            raise ValueError("only Sapling v4 transactions can be signed")
        if hash_type != C.SIGHASH_ALL:
            raise ValueError("only SIGHASH_ALL is supported")
        if self.n_shielded_spends or self.n_shielded_outputs or self.n_joinsplits:
            raise ValueError("signing transactions with shielded components is not supported")

        def blake(data: bytes, person: bytes) -> bytes:
            return hashlib.blake2b(data, digest_size=32, person=person).digest()

        prevouts = b"".join(i.serialize_outpoint() for i in self.inputs)
        sequences = b"".join(struct.pack("<I", i.sequence) for i in self.inputs)
        outputs = b"".join(o.serialize() for o in self.outputs)
        zero = b"\x00" * 32

        txin = self.inputs[input_index]
        preimage = b"".join([
            struct.pack("<I", self.header()),
            struct.pack("<I", self.version_group_id),
            blake(prevouts, b"ZcashPrevoutHash"),
            blake(sequences, b"ZcashSequencHash"),
            blake(outputs, b"ZcashOutputsHash") if self.outputs else zero,
            zero,  # hashJoinSplits
            zero,  # hashShieldedSpends
            zero,  # hashShieldedOutputs
            struct.pack("<I", self.lock_time),
            struct.pack("<I", self.expiry_height),
            struct.pack("<q", self.value_balance),
            struct.pack("<I", hash_type),
            txin.serialize_outpoint(),
            write_varint(len(txin.script_code)) + txin.script_code,
            struct.pack("<q", txin.value),
            struct.pack("<I", txin.sequence),
        ])
        person = b"ZcashSigHash" + struct.pack("<I", branch_id)
        return blake(preimage, person)

    def sign(self) -> None:
        for idx, txin in enumerate(self.inputs):
            if txin.secret is None or txin.pubkey is None:
                raise ValueError(f"missing key for input {idx}")
            if txin.is_stakeguard:
                txin.script_sig = push_data(smart_signature(txin.pubkey, sign_digest_compact(
                    txin.secret, self.sighash(idx))))
                continue
            sig = sign_digest(txin.secret, self.sighash(idx)) + bytes([C.SIGHASH_ALL])
            txin.script_sig = push_data(sig) if txin.is_p2pk else push_data(sig) + push_data(txin.pubkey)

    def estimated_size(self) -> int:
        # Each signed P2PKH input is about 148 bytes; P2PK inputs about 114; StakeGuard inputs 146.
        base = 4 + 4 + 3 + 3 + 4 + 4 + 8 + 3
        ins = sum(146 if i.is_stakeguard else 114 if i.is_p2pk else 148 for i in self.inputs)
        outs = sum(8 + 1 + len(o.script) for o in self.outputs)
        return base + ins + outs
