#!/bin/bash
# Reconcile revenue for watchdog
cd "/home/userland/D.L/watchdog"
python3 scripts/revenue_reconciliation.py data/watchdog.db ${@}
