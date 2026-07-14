#!/bin/bash
# Reconcile revenue for hotswap
cd "/home/userland/D.L/hotswap"
python3 scripts/revenue_reconciliation.py data/hotswap.db ${@}
