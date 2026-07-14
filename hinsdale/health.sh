#!/bin/bash
# Health check for hinsdale
cd "/home/userland/D.L/hinsdale"
python3 scripts/chain_monitor.py data/hinsdale.db ${@}
