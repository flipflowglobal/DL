#!/bin/bash
# Reconcile revenue for scripts
cd "/home/userland/D.L/scripts"
python3 scripts/revenue_reconciliation.py data/scripts.db ${@}
