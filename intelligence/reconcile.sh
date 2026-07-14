#!/bin/bash
# Reconcile revenue for intelligence
cd "/home/userland/D.L/intelligence"
python3 scripts/revenue_reconciliation.py data/intelligence.db ${@}
