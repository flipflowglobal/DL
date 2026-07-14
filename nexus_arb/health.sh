#!/bin/bash
# Health check for nexus_arb
cd "/home/userland/D.L/nexus_arb"
python3 scripts/chain_monitor.py data/nexus_arb.db ${@}
