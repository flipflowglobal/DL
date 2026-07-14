#!/bin/bash
# Health check for core
cd "/home/userland/D.L/core"
python3 scripts/chain_monitor.py data/core.db ${@}
