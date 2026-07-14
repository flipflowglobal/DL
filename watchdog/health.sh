#!/bin/bash
# Health check for watchdog
cd "/home/userland/D.L/watchdog"
python3 scripts/chain_monitor.py data/watchdog.db ${@}
