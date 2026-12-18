"""Verus mainnet chain parameters."""

COIN = 100_000_000
TICKER = "VRSC"

# Base58 version bytes (src/chainparams.cpp in VerusCoin)
PUBKEY_ADDRESS = 60    # R...
SCRIPT_ADDRESS = 85    # b...
SECRET_KEY = 188       # WIF prefix
IDENTITY_ADDRESS = 102  # i...

# BIP32 / BIP44
BIP32_HARDENED = 0x80000000
COIN_TYPE = 141  # SLIP-44 coin type shared by Komodo-family chains, used by Verus wallets
GAP_LIMIT = 20
CHANGE_GAP_LIMIT = 6
# Blocks of recent history fetched from verusd for addresses the Electrum server won't serve (~30 days)
FALLBACK_HISTORY_BLOCKS = 43_200

# Transaction format: Sapling (v4, overwintered)
SAPLING_TX_VERSION = 4
SAPLING_VERSION_GROUP_ID = 0x892F2085
OVERWINTER_VERSION_GROUP_ID = 0x03C48270
SAPLING_BRANCH_ID = 0x76B809BB
TX_EXPIRY_DELTA = 100  # matches verusd default

SIGHASH_ALL = 0x01
# Coinbase outputs (mining and staking rewards) can be spent once they are this many blocks deep.
COINBASE_MATURITY = 100

# Fees (satoshis)
MIN_RELAY_FEE = 10_000      # 0.0001 VRSC, the standard Verus fee
FEE_PER_KB = 10_000
DUST_THRESHOLD = 1_000

# Electrum protocol
ELECTRUM_PROTOCOL = "1.4"
CLIENT_NAME = "verus-electrum-wallet"
