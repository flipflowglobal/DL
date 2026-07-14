#!/bin/bash
# Reconcile revenue for core
cd "/home/userland/D.L/core"
python3 scripts/revenue_reconciliation.py data/core.db ${@}
