#!/bin/bash
# Health check for intelligence
cd "/home/userland/D.L/intelligence"
python3 scripts/chain_monitor.py data/intelligence.db ${@}
