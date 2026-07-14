#!/bin/bash
# Health check for DL_SYSTEM
cd "/home/userland/D.L/DL_SYSTEM"
python3 scripts/chain_monitor.py data/DL_SYSTEM.db ${@}
