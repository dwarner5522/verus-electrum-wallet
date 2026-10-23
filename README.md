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
./dist/Verus_Electrum_Wallet-0.2.0-x86_64.AppImage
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

**verusd RPC** (needed only for private features): default port `27486`. Umbrel apps usually keep RPC inside
Docker, so you may need to:
1. Find the credentials in the app's `VRSC.conf` (`rpcuser=` / `rpcpassword=`) under
   `~/umbrel/app-data/<verus-app>/…/VRSC.conf`.
2. Make sure it has `rpcallowip=<your LAN subnet, e.g. 192.168.1.0/24>` and the wallet isn't disabled
   (`disablewallet=0`).
3. Publish port `27486` in the app's `docker-compose.yml`, then restart the app.

**Alternative: through the Umbrel MCP Server app.** If you can't change `rpcallowip`, set
*Connection* to "Through the Umbrel MCP server" and enter its URL (e.g. `http://192.168.1.88:2119/mcp`)
and bearer token. Calls then go through the MCP server's `verus_rpc` tool, which runs on the Umbrel itself.
Everything on the Private tab works this way except exporting viewing or spending keys, which that server
does not allow.

Only expose RPC on your LAN, never to the internet. Back up the node's z-keys separately
(right-click a z-address → *Export spending key*, or back up `wallet.dat`), because the seed in this
wallet does **not** cover them.

## Notes

- Only confirmed coins are spent (Verus blocks are about 1 minute apart). Fee: 0.0001 VRSC minimum, 0.0001/kB.
- Transactions are Sapling v4 with ZIP-243 signatures (branch `0x76b809bb`) and expiry = tip + 100.
- Both P2PKH and P2PK (mining/staking reward) outputs of your keys are tracked and spendable.
- Sending to VerusID `i-` addresses isn't supported in light mode; use the identity's R-address.
- Very busy addresses (e.g. staking, with 10,000+ transactions) can exceed ElectrumX's `MAX_SEND` (1 MB by
  default). The wallet still shows their correct balance and can spend from them, and with verusd RPC enabled
  it lists their last ~30 days of history from the node. To see the full history, raise `MAX_SEND`
  (e.g. `10000000`) in the Electrum service's environment and restart the app.

## Tests

```bash
.venv/bin/python -m pytest -q tests                      # offline
VERUS_LIVE_TESTS=1 .venv/bin/python -m pytest -q tests   # also syncs against public Verus servers
```
