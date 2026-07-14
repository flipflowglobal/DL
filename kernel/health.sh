#!/bin/bash
# Health check for kernel
cd "/home/userland/D.L/kernel"
python3 scripts/chain_monitor.py data/kernel.db ${@}
