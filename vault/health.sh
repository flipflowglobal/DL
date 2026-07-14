#!/bin/bash
# Health check for vault
cd "/home/userland/D.L/vault"
python3 scripts/chain_monitor.py data/vault.db ${@}
