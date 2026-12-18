import os
from decimal import Decimal

import pytest

from verus_wallet import constants as C
from verus_wallet.electrum import ElectrumError
from verus_wallet.crypto import (BIP32Node, address_to_script, b58check_decode, decode_address,
                                 decode_wif, encode_wif, is_sapling_address, is_transparent_address,
                                 pubkey_from_secret, pubkey_to_address, script_to_address, verify_digest,
                                 _ripemd160_pure, ripemd160)
from verus_wallet.rpc import memo_from_hex, memo_to_hex
from verus_wallet.storage import WrongPassword, load_encrypted, save_encrypted
from verus_wallet.transaction import Transaction, TxIn, TxOut
from verus_wallet.wallet import (Key, Utxo, Wallet, WalletError, fmt_amount, legacy_seed_to_secret,
                                 parse_amount)

MNEMONIC = ("abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon "
            "abandon about")


def test_bip32_vector_1():
    node = BIP32Node.from_seed(bytes.fromhex("000102030405060708090a0b0c0d0e0f"))
    assert node.pubkey.hex() == "0339a36013301597daef41fbe593a02cc513d0b55527ec2df1050e2e8ff49c85c2"
    child = node.derive("m/0'/1/2'/2/1000000000")
    assert child.pubkey.hex() == "022a471424da5e657499d1ff51cb43c47481a03b1e77f951fe64cec9f5a48f7011"


def test_public_derivation_matches_private():
    acct = BIP32Node.from_seed(b"\x01" * 32).derive("m/44'/141'/0'")
    assert acct.child(0).child(5).pubkey == acct.neutered().child(0).child(5).pubkey


def test_ripemd_fallback():
    for msg in (b"", b"abc", b"a" * 200):
        assert _ripemd160_pure(msg) == ripemd160(msg)


def test_addresses_and_wif():
    secret = bytes.fromhex("01" * 32)
    pub = pubkey_from_secret(secret)
    addr = pubkey_to_address(pub)
    assert addr.startswith("R") and is_transparent_address(addr)
    assert script_to_address(address_to_script(addr)) == addr
    wif = encode_wif(secret)
    assert wif.startswith("U")
    assert decode_wif(wif) == (secret, True)
    assert not is_transparent_address(addr[:-1] + ("1" if addr[-1] != "1" else "2"))
    assert decode_address(addr)[0] == C.PUBKEY_ADDRESS
    assert is_sapling_address("zs1" + "q" * 75)


def test_legacy_seed_is_valid_key():
    secret = legacy_seed_to_secret("my verus desktop seed words")
    assert len(secret) == 32 and secret[0] & 7 == 0 and secret[31] & 0x40
    pubkey_from_secret(secret)


def test_amounts():
    assert parse_amount("1.5") == 150_000_000
    assert parse_amount("0.00000001") == 1
    assert fmt_amount(150_000_000) == "1.50000000"
    assert fmt_amount(-1, signed=True) == "-0.00000001"
    with pytest.raises(WalletError):
        parse_amount("0.000000001")
    with pytest.raises(WalletError):
        parse_amount("abc")


def test_memo_roundtrip():
    assert memo_from_hex(memo_to_hex("hello") + "00" * 507) == "hello"
    assert memo_from_hex("f6" + "00" * 511) == ""


def test_storage_roundtrip(tmp_path):
    p = tmp_path / "w.json"
    save_encrypted(p, {"a": 1}, "pw")
    assert load_encrypted(p, "pw") == {"a": 1}
    with pytest.raises(WrongPassword):
        load_encrypted(p, "nope")
    assert (p.stat().st_mode & 0o777) == 0o600


def test_wallet_create_and_reopen(tmp_path):
    p = tmp_path / "w.json"
    w = Wallet.create(p, "pw", mnemonic=MNEMONIC)
    first = w.receive_keys[0].address
    assert first.startswith("R") and len(w.receive_keys) == C.GAP_LIMIT
    assert w.receive_keys[0].path == "m/44'/141'/0'/0/0"
    w2 = Wallet.open(p, "pw")
    assert w2.receive_keys[0].address == first
    assert w2.receive_address() == first
    with pytest.raises(WalletError):
        Wallet.create(tmp_path / "bad.json", "pw", mnemonic="abandon " * 12)


def _funded_wallet(tmp_path, values, p2pk_first=False):
    w = Wallet.create(tmp_path / "w.json", "pw", mnemonic=MNEMONIC)
    k = w.receive_keys[0]
    w.state.tip_height = 1000
    for n, v in enumerate(values):
        script = k.scripts[1] if (p2pk_first and n == 0) else k.scripts[0]
        w.state.utxos.append(Utxo(f"{n + 1:064x}", n, v, 900, k, script))
    return w


def _verify_all(tx: Transaction):
    reparsed = Transaction.parse(tx.serialize())
    assert reparsed.txid() == tx.txid()
    for idx, txin in enumerate(tx.inputs):
        ss = txin.script_sig
        sig = ss[1:1 + ss[0]]
        assert sig[-1] == C.SIGHASH_ALL
        assert verify_digest(txin.pubkey, sig[:-1], tx.sighash(idx))
        if txin.is_p2pk:
            assert len(ss) == 1 + ss[0]
        else:
            assert ss[1 + ss[0]:] == bytes([33]) + txin.pubkey


def test_build_and_sign_with_change(tmp_path):
    w = _funded_wallet(tmp_path, [5 * C.COIN, 3 * C.COIN], p2pk_first=True)
    dest = Wallet.create(tmp_path / "d.json", "pw", mnemonic=Wallet.generate_mnemonic()).receive_address()
    tx, fee = w.build_transaction(dest, 6 * C.COIN)
    assert fee == C.MIN_RELAY_FEE
    assert len(tx.inputs) == 2 and len(tx.outputs) == 2
    assert tx.outputs[0].value == 6 * C.COIN
    assert tx.outputs[1].value == 2 * C.COIN - fee
    assert w.is_mine(script_to_address(tx.outputs[1].script))
    assert tx.expiry_height == 1000 + C.TX_EXPIRY_DELTA
    assert tx.header() == 0x80000004 and tx.version_group_id == C.SAPLING_VERSION_GROUP_ID
    _verify_all(tx)


def test_send_max_and_insufficient(tmp_path):
    w = _funded_wallet(tmp_path, [C.COIN, C.COIN])
    dest = w.receive_keys[3].address
    tx, fee = w.build_transaction(dest, 0, send_max=True)
    assert len(tx.outputs) == 1 and tx.outputs[0].value == 2 * C.COIN - fee
    _verify_all(tx)
    with pytest.raises(WalletError, match="insufficient"):
        w.build_transaction(dest, 2 * C.COIN)


def test_unconfirmed_not_spent(tmp_path):
    w = _funded_wallet(tmp_path, [C.COIN])
    w.state.utxos[0].height = 0
    with pytest.raises(WalletError, match="no confirmed"):
        w.build_transaction(w.receive_keys[1].address, C.COIN // 2)


def test_import_wif(tmp_path):
    secret = bytes.fromhex("02" * 32)
    w = Wallet.create(tmp_path / "w.json", "pw", wifs=[encode_wif(secret)])
    assert not w.has_seed
    assert w.receive_address() == pubkey_to_address(pubkey_from_secret(secret))
    with pytest.raises(WalletError):
        w.import_wif(encode_wif(secret))


# --------------------------------------------------------------------------- live network
LIVE = os.environ.get("VERUS_LIVE_TESTS") == "1"


@pytest.mark.skipif(not LIVE, reason="set VERUS_LIVE_TESTS=1 to run against public Verus Electrum servers")
def test_live_sync_with_real_history(tmp_path):
    """Watch a real key found on-chain (pubkey only) and check balance/history sync."""
    from verus_wallet.electrum import ElectrumClient, ElectrumError
    client = ElectrumClient("el0.verus.io", 17485)
    client.connect()
    tip = client.tip()["height"]
    state = None
    for height in range(tip - 1, tip - 80, -1):
        try:
            txid = client.call("blockchain.transaction.id_from_pos", height, 1)
        except ElectrumError:
            continue  # block contains only the coinbase
        tx = Transaction.from_hex(client.get_transaction(txid))
        pubs = [i.script_sig[-33:] for i in tx.inputs
                if i.script_sig and i.script_sig[0] < 75 and len(i.script_sig) == i.script_sig[0] + 35]
        if not pubs:
            continue
        w = Wallet.create(tmp_path / f"w{height}.json", "pw", mnemonic=MNEMONIC)
        w.imported_keys.append(Key(b"\x01" * 32, pubs[0], pubkey_to_address(pubs[0]), "watch"))
        try:
            state = w.sync(client)
        except WalletError as e:
            assert "too many transactions" in str(e)  # server history limit: try another address
            continue
        break
    assert state is not None, "no syncable P2PKH spender found in recent blocks"
    assert state.tip_height >= tip
    assert state.history, "expected history for an address that spent recently"
    item = state.history[0]
    assert item.txid and (item.height <= 0 or item.timestamp)
    assert any(h.delta < 0 for h in state.history)
    spent = [h for h in state.history if h.delta < 0 and h.fee is not None]
    assert all(h.fee >= 0 for h in spent)
    assert state.confirmed + state.unconfirmed == sum(u.value for u in state.utxos)


class _FakeElectrum:
    """Mimics ElectrumX 1.8.6: one huge history overflows MAX_SEND and fails its whole batch."""

    def __init__(self, big_hash: str, utxo_value: int):
        self.big, self.value = big_hash, utxo_value

    def tip(self):
        return {"height": 5000}

    def batch(self, calls):
        hashes = [p[0] for _, p in calls]
        if any(m.endswith("get_history") for m, _ in calls) and self.big in hashes:
            return [ElectrumError("response too large (over 1,000,000 bytes")] * len(calls)
        out = []
        for m, p in calls:
            try:
                out.append(self.call(m, *p))
            except ElectrumError as e:
                out.append(e)  # the real client returns per-item errors in place
        return out

    def call(self, method, *params):
        if method.endswith("get_history"):
            if params[0] == self.big:
                raise ElectrumError("response too large (over 1,000,000 bytes")
            return []
        if method.endswith("listunspent"):
            return [{"tx_hash": "ab" * 32, "tx_pos": 0, "value": self.value, "height": 4900}] \
                if params[0] == self.big else []
        if method.endswith("transaction.get") or method.endswith("block.header"):
            raise ElectrumError("not needed")
        raise AssertionError(method)


class _FakeRPC:
    def __init__(self):
        self.calls = []

    def call(self, method, query):
        self.calls.append((query["start"], query["end"]))
        return [{"txid": "cd" * 32, "height": 4990}]


def test_oversized_history_falls_back(tmp_path):
    from verus_wallet.crypto import script_hash
    w = Wallet.create(tmp_path / "w.json", "pw", mnemonic=MNEMONIC)
    big = w.receive_keys[3]
    client = _FakeElectrum(script_hash(big.scripts[0]), 7 * C.COIN)

    state = w.sync(client)  # no RPC: balance still correct, history unavailable
    assert w._oversized == {big.address}
    assert state.confirmed == 7 * C.COIN and len(state.utxos) == 1
    assert any("MAX_SEND" in n for n in state.notices)

    rpc = _FakeRPC()
    w.sync(client, rpc)
    w.sync(client, rpc)
    assert rpc.calls[0] == (max(1, 5000 - C.FALLBACK_HISTORY_BLOCKS), 5000)
    assert len(rpc.calls) == 1  # second sync at the same tip has nothing new to scan
    assert w._big_history[big.address]["txs"] == {"cd" * 32: 4990}


def test_chain_cache_roundtrip(tmp_path):
    p = tmp_path / "w.json"
    w = Wallet.create(p, "pw", mnemonic=MNEMONIC)
    tx = Transaction(inputs=[TxIn("11" * 32, 0)], outputs=[TxOut(5, w.receive_keys[0].scripts[0])])
    w._store_tx(tx.txid(), tx.to_hex())
    w._header_time[123] = 1_700_000_000
    w.save_cache()
    assert w.cache_path.exists() and (w.cache_path.stat().st_mode & 0o777) == 0o600
    assert b"11" * 32 not in w.cache_path.read_bytes()  # encrypted, not plain hex

    w2 = Wallet.open(p, "pw")
    assert w2._get_tx(tx.txid()).txid() == tx.txid()
    assert w2._header_time == {123: 1_700_000_000}

    w2.change_password("pw", "new-pw")
    assert Wallet.open(p, "new-pw")._have_tx(tx.txid())

    # A cache that belongs to a different wallet is ignored
    other = Wallet.create(tmp_path / "o.json", "new-pw", mnemonic=Wallet.generate_mnemonic())
    other.cache_path.write_bytes(w.cache_path.read_bytes())
    assert not Wallet.open(tmp_path / "o.json", "new-pw")._raw_txs


def test_timeout_does_not_resend(monkeypatch):
    """A busy server must not get the same request again after a timeout (it would pile up work)."""
    import json as _json
    import socket
    import threading
    from verus_wallet.electrum import ElectrumClient

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    received = []

    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            buf = b""
            while True:
                try:
                    chunk = conn.recv(4096)
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    msg = _json.loads(line)
                    received.append(msg["method"])
                    if msg["method"] == "server.version":  # answer the handshake, ignore the rest
                        conn.sendall(_json.dumps({"id": msg["id"], "result": ["fake", "1.4"]}).encode() + b"\n")

    threading.Thread(target=serve, daemon=True).start()
    client = ElectrumClient("127.0.0.1", srv.getsockname()[1], timeout=0.5)
    with pytest.raises(ConnectionError, match="did not answer"):
        client.call("blockchain.scripthash.get_history", "00")
    srv.close()
    assert received.count("blockchain.scripthash.get_history") == 1
    assert not client.connected


def test_rpc_falls_back_to_mcp_when_refused(monkeypatch):
    """After a Verus Node app update drops -rpcallowip, private features keep working through MCP."""
    from verus_wallet import rpc as rpc_mod

    class Direct:
        url = "http://node:27486/"
        refused = True
        calls = 0

        def call(self, method, *params):
            Direct.calls += 1
            if Direct.refused:
                raise rpc_mod.RPCRefused("403")
            return "direct"

    class MCP:
        def call(self, method, *params):
            return "mcp"

    now = [1000.0]
    monkeypatch.setattr(rpc_mod.time, "monotonic", lambda: now[0])
    fb = rpc_mod.FallbackRPC(Direct(), MCP())
    assert fb.call("getinfo") == "mcp" and fb.using_fallback
    assert fb.call("getinfo") == "mcp" and Direct.calls == 1  # no direct retry yet
    Direct.refused = False  # the user restored rpcallowip
    now[0] += rpc_mod.FallbackRPC.RETRY_DIRECT_SECONDS
    assert fb.call("getinfo") == "direct" and not fb.using_fallback


def test_make_rpc_wraps_direct_with_fallback_only_when_mcp_is_configured():
    from verus_wallet.rpc import FallbackRPC, VerusRPC, make_rpc
    from verus_wallet.storage import RPCConfig

    with_mcp = RPCConfig(enabled=True, mode="direct", user="u", password="p", mcp_url="http://x/mcp",
                         mcp_token="t")
    assert isinstance(make_rpc(with_mcp), FallbackRPC)
    without = RPCConfig(enabled=True, mode="direct", user="u", password="p")
    assert type(make_rpc(without)) is VerusRPC


# A real StakeGuard staking reward (block 4,367,170): 1-of-2 over the staker's key ID and the StakeGuard key.
STAKEGUARD_SCRIPT = bytes.fromhex(
    "3c0403000102146a21db2e84ccc323860f4570f83ea932f4e9514a2103166b7813a4855a88e9ef7340a692ef3c2decedfdc2c75"
    "63ec79537e89667d935cc4c8c0403010101146a21db2e84ccc323860f4570f83ea932f4e9514a49018189c5428189b97c70d5ee"
    "14ef9757970b54fb5f30ab733c3199387b653340557383803be0a1732c1cc0fa766fec5b1efb146174a592f580218d72105733"
    "87a983c03400000000002704030101012103166b7813a4855a88e9ef7340a692ef3c2decedfdc2c7563ec79537e89667d93575")


def test_stakeguard_script_recognised():
    from verus_wallet.crypto import stakeguard_spenders
    spenders = stakeguard_spenders(STAKEGUARD_SCRIPT)
    assert bytes.fromhex("6a21db2e84ccc323860f4570f83ea932f4e9514a") in spenders  # RJxNGDdf…'s key ID
    assert stakeguard_spenders(address_to_script("RJxNGDdfnonhQAqkLRhLKw8nXaFtr1jAjX")) == []
    # The block's fee-pool output is a smart output too, but not StakeGuard.
    fee_pool = bytes.fromhex("1a040300010114a23f82866c21819f55a1668ba7b9932e6d326b1ecc35040314010114a23f8286"
                             "6c21819f55a1668ba7b9932e6d326b1e1a011af5b8015c64d39ab44c60ead8317f9f5a9b6c4c80f4a4680175")
    assert stakeguard_spenders(fee_pool) == []


def test_stakeguard_reward_is_spent_with_a_smart_signature(tmp_path):
    """Same layout and signing hash as the CLI wallet's spend of a StakeGuard reward (tx e5f2372d…)."""
    from coincurve import PublicKey
    from coincurve.ecdsa import cdata_to_der, deserialize_compact
    from verus_wallet.crypto import hash160
    w = Wallet.create(tmp_path / "w.json", "password123", mnemonic=MNEMONIC)
    k = w.receive_keys[0]
    # The on-chain script with the staker's key ID swapped for this wallet's key.
    script = STAKEGUARD_SCRIPT.replace(bytes.fromhex("6a21db2e84ccc323860f4570f83ea932f4e9514a"), hash160(k.pubkey))
    assert w._learn_stakeguard(script) and script in w._scripts(k)
    tip = 1000
    reward = Utxo("ab" * 32, 0, 300_000_000, tip - C.COINBASE_MATURITY + 1, k, script, coinbase=True)
    w.state.tip_height, w.state.utxos = tip, [reward]
    tx, fee = w.build_transaction(w.receive_keys[1].address, 0, send_max=True)

    body = tx.inputs[0].script_sig[2:]
    assert tx.inputs[0].script_sig[:2] == bytes([0x4C, len(body)])
    assert body[:5] == bytes([1, C.SIGHASH_ALL, 1, 1, 33]) and body[5:38] == k.pubkey and body[38] == 64
    der = cdata_to_der(deserialize_compact(body[39:103]))
    assert PublicKey(k.pubkey).verify(der, tx.sighash(0), hasher=None)
    assert tx.outputs[0].value == 300_000_000 - fee


def test_immature_rewards_are_not_spent(tmp_path):
    w = Wallet.create(tmp_path / "w.json", "password123", mnemonic=MNEMONIC)
    k = w.receive_keys[0]
    tip = 1000
    young = Utxo("cd" * 32, 0, 300_000_000, tip - 10, k, k.scripts[0], coinbase=True)
    w.state.tip_height, w.state.utxos, w.state.immature = tip, [young], young.value
    with pytest.raises(WalletError, match="still maturing"):
        w.build_transaction(w.receive_keys[1].address, 0, send_max=True)
