#!/bin/bash
# Reconcile revenue for DL_SYSTEM
cd "/home/userland/D.L/DL_SYSTEM"
python3 scripts/revenue_reconciliation.py data/DL_SYSTEM.db ${@}
