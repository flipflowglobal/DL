#!/bin/bash
# Reconcile revenue for engine
cd "/home/userland/D.L/engine"
python3 scripts/revenue_reconciliation.py data/engine.db ${@}
