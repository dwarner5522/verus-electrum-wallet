#!/usr/bin/env bash
# Launch the Verus Electrum Wallet from this directory's virtualenv.
cd "$(dirname "$0")" && exec .venv/bin/python -m verus_wallet "$@"
