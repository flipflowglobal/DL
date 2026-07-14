#!/bin/bash
# Health check for scripts
cd "/home/userland/D.L/scripts"
python3 scripts/chain_monitor.py data/scripts.db ${@}
