"""Transparent (R-address) HD wallet backed by an Electrum server."""

from __future__ import annotations

import hashlib
import json
import struct
import time
import threading
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from mnemonic import Mnemonic

from . import constants as C
from .crypto import (BIP32Node, address_to_script, decode_wif, encode_wif, hash160,
                     is_transparent_address, p2pk_script, p2pkh_script, pubkey_from_secret,
                     pubkey_to_address, script_hash, script_to_address, sha256, stakeguard_spenders)
from .electrum import ElectrumClient, ElectrumError
from .storage import load_encrypted, save_encrypted

CACHE_VERSION = 1
# Requests per batch: small enough that a busy server answers each well within the timeout
TX_BATCH = 20
HEADER_BATCH = 50
from .transaction import Transaction, TxIn, TxOut


class WalletError(Exception):
    pass


def to_sats(amount: Decimal | str | float) -> int:
    d = Decimal(str(amount))
    sats = d * C.COIN
    if sats != sats.to_integral_value():
        raise WalletError("amount has more than 8 decimal places")
    return int(sats)


def fmt_amount(sats: int, signed: bool = False) -> str:
    sign = "-" if sats < 0 else ("+" if signed and sats > 0 else "")
    whole, frac = divmod(abs(sats), C.COIN)
    return f"{sign}{whole:,}.{frac:08d}"


def legacy_seed_to_secret(seed_phrase: str) -> bytes:
    """Verus Desktop / Verus Mobile (Agama-style) passphrase -> single private key."""
    b = bytearray(sha256(seed_phrase.encode()))
    b[0] &= 248
    b[31] &= 127
    b[31] |= 64
    return bytes(b)


@dataclass(eq=False)  # identity-hashed so keys can index dicts
class Key:
    secret: bytes
    pubkey: bytes
    address: str
    path: str                  # "m/44'/141'/0'/0/3" or "imported"
    is_change: bool = False

    @property
    def scripts(self) -> list[bytes]:
        # P2PKH for ordinary payments, P2PK for mining/staking rewards paid to the pubkey.
        return [p2pkh_script(self.pubkey), p2pk_script(self.pubkey)]


@dataclass
class Utxo:
    txid: str
    vout: int
    value: int
    height: int
    key: Key
    script: bytes
    coinbase: bool = False     # a mining or staking reward; spendable once COINBASE_MATURITY deep

    @property
    def outpoint(self) -> tuple[str, int]:
        return self.txid, self.vout

    @property
    def is_stakeguard(self) -> bool:
        return bool(stakeguard_spenders(self.script))

    def mature(self, tip: int) -> bool:
        return self.height > 0 and (not self.coinbase or tip - self.height + 1 >= C.COINBASE_MATURITY)


@dataclass
class HistoryItem:
    txid: str
    height: int               # <= 0 means unconfirmed (mempool)
    delta: int                # net effect on the wallet, in satoshis
    fee: int | None
    timestamp: int | None
    counterparty: str         # best-effort "to"/"from" address
    confirmations: int = 0


@dataclass
class WalletState:
    tip_height: int = 0
    confirmed: int = 0
    unconfirmed: int = 0
    immature: int = 0          # confirmed staking/mining rewards not yet COINBASE_MATURITY deep
    utxos: list[Utxo] = field(default_factory=list)
    history: list[HistoryItem] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)


class Wallet:
    def __init__(self, path: Path, password: str, data: dict):
        self.path = Path(path)
        self._password = password
        self.data = data
        self.data.setdefault("imported", [])
        self.data.setdefault("receive_count", C.GAP_LIMIT)
        self.data.setdefault("change_count", C.CHANGE_GAP_LIMIT)
        self.data.setdefault("labels", {})
        self.data.setdefault("used", [])
        # StakeGuard staking-reward outputs paid to our keys: script hex -> address. The Electrum server
        # only finds them by their exact script, which differs for every stake, so they are learned
        # (see _learn_stakeguard_*) and then followed like any other script.
        self.data.setdefault("stakeguard", {})
        self.lock = threading.RLock()
        self.state = WalletState()
        self._tx_cache: dict[str, Transaction] = {}  # parsed on first use
        self._raw_txs: dict[str, str] = {}           # txid -> raw hex; persisted in the cache file
        self._header_time: dict[int, int] = {}
        self._cache_dirty = False
        self._pending_spent: set[tuple[str, int]] = set()
        # Addresses whose full history the Electrum server refuses to send (ElectrumX MAX_SEND)
        self._oversized: set[str] = set()
        self._big_history: dict[str, dict] = {}  # address -> {"scanned_to": height, "txs": {txid: height}}

        self._account: BIP32Node | None = None
        if data.get("mnemonic"):
            seed = Mnemonic.to_seed(data["mnemonic"], data.get("passphrase", ""))
            self._account = BIP32Node.from_seed(seed).derive(f"m/44'/{C.COIN_TYPE}'/0'")
        self.receive_keys: list[Key] = []
        self.change_keys: list[Key] = []
        self.imported_keys: list[Key] = []
        for wif in data["imported"]:
            self.imported_keys.append(self._key_from_wif(wif))
        self._extend("receive", data["receive_count"])
        self._extend("change", data["change_count"])
        self._load_cache()

    # ------------------------------------------------------------------ creation / persistence
    @staticmethod
    def generate_mnemonic() -> str:
        return Mnemonic("english").generate(strength=256)

    @staticmethod
    def check_mnemonic(words: str) -> bool:
        return Mnemonic("english").check(" ".join(words.split()))

    @classmethod
    def create(cls, path: Path, password: str, mnemonic: str | None = None,
               passphrase: str = "", wifs: list[str] | None = None) -> "Wallet":
        data = {"imported": list(wifs or [])}
        if mnemonic:
            mnemonic = " ".join(mnemonic.lower().split())
            if not cls.check_mnemonic(mnemonic):
                raise WalletError("invalid BIP39 seed phrase (check spelling and word order)")
            data["mnemonic"] = mnemonic
            data["passphrase"] = passphrase
        elif not wifs:
            raise WalletError("a seed phrase or private key is required")
        for w in data["imported"]:
            decode_wif(w)  # validate
        wallet = cls(path, password, data)
        wallet.save()
        return wallet

    @classmethod
    def open(cls, path: Path, password: str) -> "Wallet":
        return cls(path, password, load_encrypted(Path(path), password))

    def save(self) -> None:
        with self.lock:
            save_encrypted(self.path, self.data, self._password)

    # ------------------------------------------------------------------ chain-data cache
    # Transactions and block times downloaded from the server, kept in an encrypted file next
    # to the wallet so a restart doesn't re-download thousands of transactions.
    @property
    def cache_path(self) -> Path:
        return self.path.with_suffix(".cache")

    def _cache_owner(self) -> str:
        """Ties the cache to this wallet's keys so a swapped wallet file never uses stale data."""
        ident = json.dumps([self.data.get("mnemonic"), self.data.get("passphrase"), self.data["imported"]])
        return hashlib.sha256(ident.encode()).hexdigest()

    def _load_cache(self) -> None:
        if not self.cache_path.exists():
            return
        try:
            cache = load_encrypted(self.cache_path, self._password)
        except Exception:  # noqa: BLE001 - a bad cache only costs a re-download
            return
        if cache.get("version") != CACHE_VERSION or cache.get("owner") != self._cache_owner():
            return
        self._raw_txs = cache.get("txs", {})
        self._header_time = {int(h): t for h, t in cache.get("header_times", {}).items()}
        self._big_history = cache.get("big_history", {})

    def save_cache(self) -> None:
        with self.lock:
            save_encrypted(self.cache_path, {
                "version": CACHE_VERSION,
                "owner": self._cache_owner(),
                "txs": self._raw_txs,
                "header_times": self._header_time,
                "big_history": self._big_history,
            }, self._password, compress=True)
            self._cache_dirty = False

    def _store_tx(self, txid: str, raw_hex: str) -> None:
        self._raw_txs[txid] = raw_hex
        self._cache_dirty = True

    def _get_tx(self, txid: str) -> Transaction | None:
        tx = self._tx_cache.get(txid)
        if tx is None and txid in self._raw_txs:
            try:
                tx = self._tx_cache[txid] = Transaction.from_hex(self._raw_txs[txid])
            except ValueError:
                del self._raw_txs[txid]  # corrupt entry; it will be fetched again
        return tx

    def _have_tx(self, txid: str) -> bool:
        return txid in self._tx_cache or txid in self._raw_txs

    def check_password(self, password: str) -> bool:
        return password == self._password

    def change_password(self, old: str, new: str) -> None:
        if not self.check_password(old):
            raise WalletError("incorrect password")
        self._password = new
        self.save()
        if self.cache_path.exists():
            self.save_cache()

    # ------------------------------------------------------------------ keys
    def _key_from_wif(self, wif: str) -> Key:
        secret, compressed = decode_wif(wif)
        pub = pubkey_from_secret(secret, compressed)
        return Key(secret, pub, pubkey_to_address(pub), "imported")

    def _extend(self, chain: str, count: int) -> None:
        if self._account is None:
            return
        keys = self.receive_keys if chain == "receive" else self.change_keys
        branch = self._account.child(0 if chain == "receive" else 1)
        while len(keys) < count:
            i = len(keys)
            node = branch.child(i)
            keys.append(Key(node.secret, node.pubkey, pubkey_to_address(node.pubkey),
                            f"m/44'/{C.COIN_TYPE}'/0'/{0 if chain == 'receive' else 1}/{i}",
                            is_change=(chain == "change")))
        self.data[f"{chain}_count"] = max(self.data.get(f"{chain}_count", 0), count)

    def import_wif(self, wif: str) -> Key:
        key = self._key_from_wif(wif)
        with self.lock:
            if any(k.address == key.address for k in self.all_keys()):
                raise WalletError("that key is already in this wallet")
            self.data["imported"].append(wif.strip())
            self.imported_keys.append(key)
            self.save()
        return key

    def import_legacy_seed(self, seed_phrase: str) -> Key:
        return self.import_wif(encode_wif(legacy_seed_to_secret(seed_phrase)))

    def all_keys(self) -> list[Key]:
        return self.receive_keys + self.change_keys + self.imported_keys

    def is_mine(self, address: str) -> bool:
        return any(k.address == address for k in self.all_keys())

    @property
    def has_seed(self) -> bool:
        return self._account is not None

    @property
    def mnemonic(self) -> str | None:
        return self.data.get("mnemonic")

    def export_wif(self, address: str) -> str:
        for k in self.all_keys():
            if k.address == address:
                return encode_wif(k.secret, compressed=len(k.pubkey) == 33)
        raise WalletError("address not in wallet")

    def receive_address(self) -> str:
        """First receive address with no history (falls back to an imported key)."""
        used = set(self.data["used"])
        for k in self.receive_keys:
            if k.address not in used:
                return k.address
        if self.receive_keys:
            self._extend("receive", len(self.receive_keys) + 1)
            return self.receive_keys[-1].address
        return self.imported_keys[0].address

    def new_receive_address(self) -> str:
        """Hand out a fresh receive address beyond the current unused one."""
        with self.lock:
            if not self.has_seed:
                raise WalletError("imported-key wallets have a fixed set of addresses")
            self._extend("receive", len(self.receive_keys) + 1)
            self.save()
            return self.receive_keys[-1].address

    def _change_key(self) -> Key:
        used = set(self.data["used"])
        for k in self.change_keys:
            if k.address not in used:
                return k
        if self.change_keys:
            self._extend("change", len(self.change_keys) + 1)
            return self.change_keys[-1]
        return self.imported_keys[0]  # no seed: change returns to the first imported address

    # ------------------------------------------------------------------ sync
    def sync(self, client: ElectrumClient, rpc=None) -> WalletState:
        """Discover addresses, fetch balance, UTXOs and history. Runs on a worker thread.

        `rpc` (optional verusd backend) supplies recent history for addresses whose full history
        the Electrum server refuses to send.
        """
        with self.lock:
            tip = client.tip()["height"]
            notices: list[str] = []
            histories = self._discover(client)
            for k in histories:
                if k.address in self._oversized:
                    histories[k] = histories[k] + self._fallback_history(k.address, tip, rpc, notices)
            used = {k.address for k, h in histories.items() if h} | self._oversized
            if set(self.data["used"]) != used | set(self.data["used"]):
                self.data["used"] = sorted(used | set(self.data["used"]))
                self.save()

            fetched = {s for k in histories for s in self._scripts(k)}  # what _discover looked up
            if rpc is not None:
                self._learn_stakeguard_from_node(rpc, sorted(used), notices)
            # Merge history across all scripts and fetch transactions we don't have yet. Those can
            # reveal StakeGuard rewards that were spent (as inputs of a consolidation), whose own
            # history is then fetched too.
            for _ in range(3):
                new = [(k, s) for k in self.all_keys() for s in self._scripts(k) if s not in fetched]
                if new:
                    res = client.batch([("blockchain.scripthash.get_history", [script_hash(s)]) for _, s in new])
                    for (k, s), r in zip(new, res):
                        if isinstance(r, Exception):
                            raise r
                        histories[k] = histories.get(k, []) + r
                        fetched.add(s)
                tx_heights: dict[str, int] = {}
                for h in histories.values():
                    for item in h:
                        tx_heights[item["tx_hash"]] = item["height"]
                self._fetch_transactions(client, list(tx_heights))
                if not self._learn_stakeguard_from_txs(tx_heights):
                    break
            self._fetch_header_times(client, {h for h in tx_heights.values() if h > 0})

            active = [k for k, h in histories.items() if h or k.address in self._oversized]
            pairs = [(k, s) for k in active for s in self._scripts(k)]
            results = client.batch([("blockchain.scripthash.listunspent", [script_hash(s)]) for _, s in pairs])
            utxos: list[Utxo] = []
            for (k, s), res in zip(pairs, results):
                if isinstance(res, Exception):
                    raise res
                for u in res:
                    utxos.append(Utxo(u["tx_hash"], u["tx_pos"], u["value"], u["height"], k, s))
            # Rewards can't be spent until they mature, so note which coins are coinbase outputs.
            self._download_txs(client, sorted({u.txid for u in utxos if not self._have_tx(u.txid)}))
            for u in utxos:
                tx = self._get_tx(u.txid)
                u.coinbase = bool(tx and tx.inputs and tx.inputs[0].is_coinbase)

            # Drop locally-pending spends once the server's UTXO set no longer has them.
            server_outpoints = {u.outpoint for u in utxos}
            self._pending_spent &= server_outpoints
            utxos = [u for u in utxos if u.outpoint not in self._pending_spent]

            state = WalletState(tip_height=tip, notices=notices)
            state.utxos = utxos
            state.confirmed = sum(u.value for u in utxos if u.height > 0)
            state.unconfirmed = sum(u.value for u in utxos if u.height <= 0)
            state.immature = sum(u.value for u in utxos if u.height > 0 and not u.mature(tip))
            state.history = self._build_history(tx_heights, tip)
            self.state = state
            if self._cache_dirty:
                self.save_cache()
            return state

    def _discover(self, client: ElectrumClient) -> dict[Key, list]:
        """Fetch history for every key, extending each chain until GAP_LIMIT unused addresses."""
        histories: dict[int, tuple[Key, list]] = {}

        def fetch(keys: list[Key]):
            scripts = [self._scripts(k) for k in keys]
            res = iter(client.batch([("blockchain.scripthash.get_history", [script_hash(s)])
                                     for ss in scripts for s in ss]))
            too_large: list[Key] = []
            for k, ss in zip(keys, scripts):
                merged = []
                for r in [next(res) for _ in ss]:
                    if isinstance(r, Exception):
                        if "too large" not in str(r):
                            raise r
                        too_large.append(k)
                        break
                    merged.extend(r)
                histories[id(k)] = (k, merged)
            # ElectrumX caps a whole batch response at MAX_SEND, so one huge history makes its
            # neighbours fail too. Retry those keys one request at a time to find the real culprit.
            for k in too_large:
                merged = []
                for s in self._scripts(k):
                    try:
                        merged.extend(client.call("blockchain.scripthash.get_history", script_hash(s)))
                    except ElectrumError as e:
                        if "too large" not in str(e):
                            raise
                        self._oversized.add(k.address)  # balance/UTXOs still work; see _fallback_history
                histories[id(k)] = (k, merged)

        fetch(self.all_keys())
        for chain, gap in (("receive", C.GAP_LIMIT), ("change", C.CHANGE_GAP_LIMIT)):
            if not self.has_seed:
                break
            while True:
                keys = self.receive_keys if chain == "receive" else self.change_keys
                last_used = max((i for i, k in enumerate(keys)
                                 if histories[id(k)][1] or k.address in self._oversized), default=-1)
                needed = last_used + 1 + gap
                if needed <= len(keys):
                    break
                start = len(keys)
                self._extend(chain, needed)
                fetch(keys[start:])
        return {k: h for k, h in histories.values()}

    def _fallback_history(self, address: str, tip: int, rpc, notices: list[str]) -> list[dict]:
        """Recent history for an address the Electrum server won't fully describe, via verusd."""
        cache = self._big_history.setdefault(address, {"scanned_to": None, "txs": {}})
        limit_note = (f"{address} has more history than the Electrum server will send "
                      f"(raise MAX_SEND on the server to see all of it).")
        if rpc is None:
            notices.append(limit_note + " Its balance is correct; enable verusd RPC to list its recent "
                                        "transactions.")
        else:
            start = (cache["scanned_to"] + 1 if cache["scanned_to"] is not None
                     else max(1, tip - C.FALLBACK_HISTORY_BLOCKS))
            if start <= tip:
                try:
                    deltas = rpc.call("getaddressdeltas", {"addresses": [address], "start": start, "end": tip})
                    for d in deltas:
                        cache["txs"][d["txid"]] = d["height"]
                    cache["scanned_to"] = tip
                    self._cache_dirty = True
                except Exception as e:  # noqa: BLE001 - keep syncing with what we have
                    notices.append(f"Could not load recent history for {address} from verusd: {e}")
            days = C.FALLBACK_HISTORY_BLOCKS // 1440
            notices.append(limit_note + f" Showing its last ~{days} days of transactions from verusd.")
        return [{"tx_hash": t, "height": h} for t, h in cache["txs"].items()]

    # ------------------------------------------------------------------ StakeGuard rewards
    def _scripts(self, k: Key) -> list[bytes]:
        """Every script that pays key k: P2PKH, P2PK and the StakeGuard outputs learned for it."""
        return k.scripts + [bytes.fromhex(s) for s, a in self.data["stakeguard"].items() if a == k.address]

    def _stakeguard_owner(self, script: bytes) -> Key | None:
        spenders = stakeguard_spenders(script)
        if not spenders:
            return None
        for k in self.all_keys():
            if k.pubkey in spenders or hash160(k.pubkey) in spenders:
                return k
        return None

    def _learn_stakeguard(self, script: bytes) -> bool:
        """Remember a StakeGuard output if one of our keys can spend it; True if it was new."""
        if script.hex() in self.data["stakeguard"]:
            return False
        k = self._stakeguard_owner(script)
        if k is None:
            return False
        self.data["stakeguard"][script.hex()] = k.address
        self.save()
        return True

    def _learn_stakeguard_from_node(self, rpc, addresses: list[str], notices: list[str]) -> None:
        """Unspent StakeGuard rewards, from verusd's address index (which lists them by address)."""
        if not addresses:
            return
        try:
            unspent = rpc.call("getaddressutxos", {"addresses": addresses})
        except Exception as e:  # noqa: BLE001 - the rest of the wallet still syncs
            notices.append(f"Could not check verusd for staking rewards held in StakeGuard outputs: {e}")
            return
        for u in unspent or []:
            script = u.get("script", "")
            if script.endswith("75") and "cc" in script:  # cheap pre-filter: ... OP_CC ... OP_DROP
                self._learn_stakeguard(bytes.fromhex(script))

    def _learn_stakeguard_from_txs(self, txids) -> bool:
        """StakeGuard outputs of ours among known transactions and the outputs they spend."""
        learned = False
        for t in txids:
            tx = self._get_tx(t)
            if tx is None:
                continue
            outs = list(tx.outputs)
            for i in tx.inputs:
                prev = None if i.is_coinbase else self._get_tx(i.prev_txid)
                if prev is not None and i.prev_index < len(prev.outputs):
                    outs.append(prev.outputs[i.prev_index])
            for o in outs:
                if o.script[-1:] == b"\x75" and b"\xcc" in o.script:
                    learned |= self._learn_stakeguard(o.script)
        return learned

    def _fetch_transactions(self, client: ElectrumClient, txids: list[str]) -> None:
        self._download_txs(client, [t for t in txids if not self._have_tx(t)])
        # Fees are only shown for payments we sent, and computing one needs every input's previous
        # output. So fetch outside transactions only for txs that spend one of our own (a tx in our
        # history); received payments and staking rewards don't need them.
        ours = set(txids)
        prev = set()
        for t in txids:
            tx = self._get_tx(t)
            if tx is not None and any(i.prev_txid in ours for i in tx.inputs):
                prev.update(i.prev_txid for i in tx.inputs if not i.is_coinbase)
        self._download_txs(client, [t for t in prev if not self._have_tx(t)])

    def _download_txs(self, client: ElectrumClient, txids: list[str]) -> None:
        last_save = time.monotonic()
        for start in range(0, len(txids), TX_BATCH):
            chunk = txids[start:start + TX_BATCH]
            raws = client.batch([("blockchain.transaction.get", [t]) for t in chunk])
            for txid, raw in zip(chunk, raws):
                if isinstance(raw, Exception):
                    continue
                self._tx_cache[txid] = Transaction.from_hex(raw)
                self._store_tx(txid, raw)
            if time.monotonic() - last_save > 60:
                self.save_cache()  # keep progress of a long first sync if it is interrupted
                last_save = time.monotonic()

    def _fetch_header_times(self, client: ElectrumClient, heights: set[int]) -> None:
        missing = sorted(h for h in heights if h not in self._header_time)
        for start in range(0, len(missing), HEADER_BATCH):
            chunk = missing[start:start + HEADER_BATCH]
            headers = client.batch([("blockchain.block.header", [h]) for h in chunk])
            for h, hdr in zip(chunk, headers):
                if isinstance(hdr, str) and len(hdr) >= 208:
                    # version(4) prev(32) merkle(32) finalSaplingRoot(32) -> nTime at byte 100
                    self._header_time[h] = struct.unpack("<I", bytes.fromhex(hdr[200:208]))[0]
                    self._cache_dirty = True

    def _build_history(self, tx_heights: dict[str, int], tip: int) -> list[HistoryItem]:
        my_scripts = {s for k in self.all_keys() for s in self._scripts(k)}
        items = []
        for txid, height in tx_heights.items():
            tx = self._get_tx(txid)
            if tx is None:
                continue
            received = sum(o.value for o in tx.outputs if o.script in my_scripts)
            spent = 0
            in_total = 0
            inputs_known = True
            for i in tx.inputs:
                if i.is_coinbase:
                    inputs_known = False
                    continue
                prev = self._get_tx(i.prev_txid)
                if prev is None or i.prev_index >= len(prev.outputs):
                    inputs_known = False
                    continue
                out = prev.outputs[i.prev_index]
                in_total += out.value
                if out.script in my_scripts:
                    spent += out.value
            fee = None
            if inputs_known and tx.inputs:
                shielded_in = tx.value_balance + tx.vpub_new_total - tx.vpub_old_total
                fee = in_total + shielded_in - sum(o.value for o in tx.outputs)
            delta = received - spent
            if spent:
                others = [script_to_address(o.script) for o in tx.outputs if o.script not in my_scripts]
                others = [a for a in others if a]
                counterparty = others[0] if others else ("shielded (z)" if tx.n_shielded_outputs else "self")
            elif tx.inputs and tx.inputs[0].is_coinbase:
                counterparty = "Staking or mining reward"
            else:
                mine = [script_to_address(o.script) for o in tx.outputs if o.script in my_scripts]
                counterparty = mine[0] if mine and mine[0] else ""
            items.append(HistoryItem(
                txid=txid, height=height, delta=delta, fee=fee,
                timestamp=self._header_time.get(height) if height > 0 else None,
                counterparty=counterparty,
                confirmations=(tip - height + 1) if height > 0 else 0,
            ))
        # Newest first; mempool entries on top.
        items.sort(key=lambda it: (it.height <= 0, it.height), reverse=True)
        return items

    # ------------------------------------------------------------------ spending
    def build_transaction(self, destination: str, amount_sats: int, *, send_max: bool = False,
                          fee_override: int | None = None) -> tuple[Transaction, int]:
        """Select coins, add change, sign. Returns (signed tx, fee). Does not broadcast."""
        if not is_transparent_address(destination):
            raise WalletError("invalid Verus R-address")
        dest_script = address_to_script(destination)
        with self.lock:
            spendable = self.spendable_utxos()
            if not spendable:
                if self.state.immature:
                    raise WalletError(f"no spendable funds yet: {fmt_amount(self.state.immature)} VRSC of staking "
                                      f"rewards are still maturing ({C.COINBASE_MATURITY} blocks, about "
                                      f"{C.COINBASE_MATURITY} minutes)")
                raise WalletError("no confirmed funds available")
            spendable.sort(key=lambda u: u.value, reverse=True)

            tx = Transaction(expiry_height=self.state.tip_height + C.TX_EXPIRY_DELTA)
            selected: list[Utxo] = []

            def fee_for(n_change: int) -> int:
                if fee_override is not None:
                    return fee_override
                probe = Transaction(inputs=[TxIn("00" * 32, 0, is_p2pk=_is_p2pk(u.script),
                                                 is_stakeguard=u.is_stakeguard) for u in selected],
                                    outputs=[TxOut(0, dest_script)] + [TxOut(0, b"\x00" * 25)] * n_change)
                return max(C.MIN_RELAY_FEE, -(-probe.estimated_size() * C.FEE_PER_KB // 1000))

            if send_max:
                selected = spendable
                fee = fee_for(0)
                amount_sats = sum(u.value for u in selected) - fee
                if amount_sats <= C.DUST_THRESHOLD:
                    raise WalletError("balance is too small to cover the network fee")
                outputs = [TxOut(amount_sats, dest_script)]
            else:
                if amount_sats <= C.DUST_THRESHOLD:
                    raise WalletError("amount is below the dust threshold")
                total = 0
                fee = 0
                for u in spendable:
                    selected.append(u)
                    total += u.value
                    fee = fee_for(1)
                    if total >= amount_sats + fee:
                        break
                else:
                    raise WalletError(
                        f"insufficient funds: have {fmt_amount(total)}, need {fmt_amount(amount_sats + fee)} "
                        f"including fee")
                change = total - amount_sats - fee
                outputs = [TxOut(amount_sats, dest_script)]
                if change > C.DUST_THRESHOLD:
                    outputs.append(TxOut(change, p2pkh_script(self._change_key().pubkey)))
                else:
                    fee += change  # dust change goes to the miner

            for u in selected:
                tx.inputs.append(TxIn(u.txid, u.vout, sequence=0xFFFFFFFF, value=u.value,
                                      script_code=u.script, secret=u.key.secret,
                                      pubkey=u.key.pubkey, is_p2pk=_is_p2pk(u.script),
                                      is_stakeguard=u.is_stakeguard))
            tx.outputs = outputs
            tx.sign()
            return tx, fee

    def spendable_utxos(self) -> list[Utxo]:
        """Confirmed coins not being spent already; staking rewards only once they have matured."""
        tip = self.state.tip_height
        return [u for u in self.state.utxos if u.mature(tip) and u.outpoint not in self._pending_spent]

    def broadcast(self, client: ElectrumClient, tx: Transaction) -> str:
        try:
            txid = client.broadcast(tx.to_hex())
        except ElectrumError as e:
            raise WalletError(f"server rejected the transaction: {e}") from None
        with self.lock:
            for i in tx.inputs:
                self._pending_spent.add((i.prev_txid, i.prev_index))
            self._tx_cache[tx.txid()] = tx
            self._store_tx(tx.txid(), tx.to_hex())
        return txid

    # ------------------------------------------------------------------ labels
    def set_label(self, txid: str, label: str) -> None:
        with self.lock:
            if label:
                self.data["labels"][txid] = label
            else:
                self.data["labels"].pop(txid, None)
            self.save()

    def label(self, txid: str) -> str:
        return self.data["labels"].get(txid, "")


def _is_p2pk(script: bytes) -> bool:
    return len(script) in (35, 67) and script[-1] == 0xAC and script[0] in (33, 65)


def parse_amount(text: str) -> int:
    text = text.strip().replace(",", "")
    if not text:
        raise WalletError("enter an amount")
    try:
        sats = to_sats(text)
    except (ArithmeticError, ValueError):
        raise WalletError("invalid amount") from None
    if sats <= 0:
        raise WalletError("amount must be positive")
    return sats


__all__ = ["Wallet", "WalletError", "Key", "Utxo", "HistoryItem", "WalletState",
           "fmt_amount", "parse_amount", "to_sats"]
