# Verus Electrum Wallet

A desktop light wallet for Verus (VRSC) that connects to your own Electrum server (e.g. on Umbrel),
with private (Sapling z-address) transactions through your node's `verusd` RPC.

| Feature | How it works |
|---|---|
| Balance, history, send, receive (R-addresses) | Keys stay **in this wallet** (BIP39 seed, BIP44 `m/44'/141'/0'`). Transactions are built and signed locally and broadcast through Electrum. |
| Private z-transactions (zs-addresses) | Handled by **verusd** on your Umbrel over RPC. z-keys live in the node's `wallet.dat`. |
| Shield / unshield | Shield = *Deposit* (local → node deposit address) then *Shield* (`z_sendmany` → zs). Unshield = *Send private* to "my transparent wallet". |

The Electrum protocol only indexes transparent outputs, so no Electrum wallet can see shielded notes on
its own. That is why the private side goes through the node.

## Install & run

```bash
uv venv --python /usr/bin/python3 .venv     # or: python3 -m venv .venv
uv pip install --python .venv/bin/python -r requirements.txt
./run.sh                                    # or: .venv/bin/python -m verus_wallet
```

### AppImage (single file, no Python needed)

```bash
./packaging/build_appimage.sh                     # builds dist/Verus_Electrum_Wallet-<version>-x86_64.AppImage
./dist/Verus_Electrum_Wallet-0.2.2-x86_64.AppImage
```

The build freezes the wallet with PyInstaller (only the Qt modules it uses) and packs it with appimagetool,
which it downloads to `build/tools` the first time. The AppImage uses the same data folder as `./run.sh`.
It runs on Linux distributions with glibc 2.39 or newer (e.g. Ubuntu 24.04+), the version it was built on;
build it on an older distribution to support older systems. If it won't start, install FUSE
(`sudo apt install fuse3`) or run it with `--appimage-extract-and-run`.

The look follows the Verus Node app on Umbrel: Verus blue (`#3165d4`), the Inter typeface (bundled, OFL
licensed) and light and dark modes. Choose *Match system*, *Light* or *Dark* under **Settings → Appearance**.

On first launch you can create a new 24-word seed, restore a BIP39 seed, or import WIF keys or a
Verus Desktop / Verus Mobile "lite" seed (single-address, Agama-style). The wallet file is encrypted with
scrypt + AES-256-GCM.

Data lives in `~/.verus-electrum-wallet/` (override with `VERUS_WALLET_HOME`):
`config.json` (servers, mode 600), `default_wallet.json` (encrypted keys, labels) and
`default_wallet.cache` (encrypted, compressed copy of downloaded transactions and block times, so
restarts don't re-download your history). The cache is safe to delete; it is rebuilt on the next sync.

## Connecting to your Umbrel (0.5.4)

Fill these in on the **Settings** tab (or edit `config.json`), then press *Test*.

**Electrum server**: host `umbrel.local` (or its LAN IP). Use the port shown on the Verus Electrum app's
connect page. ElectrumX defaults are TCP `50001` / SSL `50002`; Verus's public servers use `17485`.
For SSL, leave "Verify certificate" off, because Umbrel uses a self-signed certificate.

**verusd RPC** (needed only for private features): default port `27486`. With the **Verus Node app 1.3.0-3
or newer** this works out of the box: the app accepts RPC from your local network (`192.168.x.x`) and shows
the RPC host, port, username and password on its dashboard. Copy them into the Settings tab.

With older versions, or another Verus app, add `-rpcallowip=<this computer's IP>` to `VERUSD_EXTRA_ARGS`
in the app's `docker-compose.yml` and restart the app. App updates replace that file, so re-add it after
each update.

**Fallback through the Umbrel MCP Server app.** If you also enter the MCP server's URL
(e.g. `http://192.168.1.88:2119/mcp`) and bearer token, the wallet uses it automatically whenever verusd
refuses the direct connection (HTTP 403), and goes back to direct RPC once that works again (it retries every
5 minutes). The status bar then shows "via MCP (direct RPC refused)". You can also choose "Through the Umbrel
MCP server" as the *Connection* to always use it. Everything on the Private tab works through MCP except
exporting viewing or spending keys, which that server does not allow.

Only expose RPC on your LAN, never to the internet. Back up the node's z-keys separately
(right-click a z-address → *Export spending key*, or back up `wallet.dat`), because the seed in this
wallet does **not** cover them.

## Notes

- Only confirmed coins are spent (Verus blocks are about 1 minute apart). Fee: 0.0001 VRSC minimum, 0.0001/kB.
- Transactions are Sapling v4 with ZIP-243 signatures (branch `0x76b809bb`) and expiry = tip + 100.
- Both P2PKH and P2PK (mining/staking reward) outputs of your keys are tracked and spendable.
- Staking rewards paid into a **StakeGuard** smart output are counted and spendable too. The Electrum server
  only finds those by their exact script, which is different for every stake, so the wallet learns them from
  verusd (`getaddressutxos`) and from your past consolidations, then follows them through Electrum. Without
  verusd RPC, unspent StakeGuard rewards are missing from the balance.
- Staking and mining rewards can be spent once they are 100 blocks deep; until then the Send tab shows them as
  maturing.
- Sending to VerusID `i-` addresses isn't supported in light mode; use the identity's R-address.
- Works with Verus v1.3 (VerusHash 2.3, December 2026). The switch changed only how blocks are hashed, which a
  light wallet doesn't check; transactions and signatures are unchanged (Sapling branch `0x76b809bb`).
- Very busy addresses (e.g. staking, with 10,000+ transactions) can exceed ElectrumX's `MAX_SEND` (1 MB by
  default; the Verus Node app sets 10 MB from version 1.3.0-3). The wallet still shows their correct balance and can spend from them, and with verusd RPC enabled
  it lists their last ~30 days of history from the node. To see the full history, raise `MAX_SEND`
  (e.g. `10000000`) in the Electrum service's environment and restart the app.

## Tests

```bash
.venv/bin/python -m pytest -q tests                      # offline
VERUS_LIVE_TESTS=1 .venv/bin/python -m pytest -q tests   # also syncs against public Verus servers
```
