#!/bin/bash
# Health check for engine
cd "/home/userland/D.L/engine"
python3 scripts/chain_monitor.py data/engine.db ${@}
