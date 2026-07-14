#!/bin/bash
# Health check for revenue_system
cd "/home/userland/D.L/revenue_system"
python3 scripts/chain_monitor.py data/revenue_system.db ${@}
