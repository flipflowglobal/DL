#!/bin/bash
# Health check for tests
cd "/home/userland/D.L/tests"
python3 scripts/chain_monitor.py data/tests.db ${@}
