#!/bin/bash
# Health check for hotswap
cd "/home/userland/D.L/hotswap"
python3 scripts/chain_monitor.py data/hotswap.db ${@}
